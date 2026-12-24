# Model-aware context protection for B1 Open WebUI

## Scope

The reported failure was a 77,097-token input sent to a 65,536-token runtime.
The remedy manages outgoing chat context, not stored user history. It does not
increase model context, change GGUFs, templates, sampling or reasoning defaults,
or change GPU placement, power, networking, capabilities or model isolation.

Three pinned managed text runtimes have exact checks: Qwen, DeepSeek and Laguna.
Other providers retain Open WebUI's native compaction path. The exact guard is
for Chat Completions, not a claim that every API protocol or multimodal input is
covered. Unsupported measurement shapes fail explicitly rather than claiming
an approximate count is exact.

## How it works

1. Immediately before each Open WebUI provider call, including native tool-loop
   continuations, bound and deduplicate web-tool evidence on a deep copy.
2. Ask authenticated B1 to measure the actual request with `b1_context_check`.
   B1 applies normal alias/auth/tool policies and acquires/prepares the managed
   runtime through its existing scheduler. The loopback child applies its pinned
   Jinja template and tokenizer, without generating any tokens.
3. If needed, summarize older complete transactions using the same managed model.
   Never split assistant tool calls from their matching results. Keep system and
   developer instructions, the latest user message, and the latest two complete
   transactions verbatim. Reject an individually unfit current message explicitly.
4. B1 measures again immediately before actual inference, including its own
   tool-loop rounds. Oversized non-UI clients receive a structured, actionable
   `context_budget_exceeded` error. B1 does not silently truncate those clients.

The worker hook is `/b1/runtime/context` on the existing authenticated worker
connection. No backend port or unauthenticated tokenizer endpoint is published.
LocalAI fallback behavior in the Laguna manager is retained.

### Budget policy

For a 65,536-token model, start automatic compaction at 47,185 input tokens
(72%), aiming for 36,044 (55%). Reserve the caller's explicit output allowance,
or provision 8,192 tokens of generation headroom when none is specified, plus a
256-token safety margin. Explicit output allowances can trigger compaction
earlier. The live child context, not a guessed character count, is authoritative.

**This reserve does not impose an 8,192-token generation or reasoning limit.**
Caller output limits and existing model reasoning policy are not rewritten.
Only the separate summarization task has a bounded output allowance.
That housekeeping request uses the pinned template's supported
`chat_template_kwargs.enable_thinking=false`; normal answers and tool requests
retain their original reasoning settings. The first live attempt inherited
Qwen's extended thinking and exhausted the 4,096-token summary allowance after
430.8 seconds. It failed closed without deleting history. This is why the
housekeeping task is separate from user inference policy.

Web evidence has a 64,000-character aggregate outgoing allowance and a
16,000-character per-result ceiling, scaled down for smaller contexts. JSON
escaping counts toward that allowance. Results keep a readable, explicitly
labeled excerpt; repeated results are labeled as duplicates. Original tool-call
arguments, tool IDs, source records and stored chats are not edited. Non-web
tool output is not mechanically excerpted.

Summaries are scoped to authenticated user, model, chat and current user task, with exact prefix
hashes. In-memory checkpoint reuse is bounded to 64 entries/30 minutes. A UI
restart loses this acceleration, **not** the original history; it can summarize
again. Summaries cannot preserve every detail of discarded context. Full source
text remains available for focused re-fetching or reference in saved history.

## Configuration and restart behavior

`B1_CONTEXT_BUDGET_ENABLED=true` enables the B1 contract/guard and Open WebUI's
Compose-owned compaction defaults. This appliance deliberately uses
`ENABLE_PERSISTENT_CONFIG=false`; that setting remains unchanged. DB values alone
are therefore insufficient. Compose now supplies:

```text
ENABLE_CONTEXT_COMPACTION=true
CONTEXT_COMPACTION_TOKEN_THRESHOLD=45000
CONTEXT_COMPACTION_TOKEN_CAP=48000
CONTEXT_COMPACTION_RETENTION_PERCENTAGE=40
```

For exact B1 models, the final-payload dynamic budget supersedes the native
initial-turn compactor. Other providers keep the native path. Matching saved
compaction values are recorded in the DB, without enabling arbitrary persisted
settings globally. Pinned image patchers fail a build if upstream anchors drift.

## Verification status

Implemented and deployed on 2026-09-21. Verification covered Qwen compaction and
native tool continuations, all three managed families' exact-count hooks, and
streaming through Open WebUI. This was not a new model-quality or long-context
hardware qualification campaign.

Confirmed so far:

- 20 budget/compaction/patch tests; 6 routing/lease tests.
- 54 existing scheduler tests; 42 existing UI tests passed, 2 skipped because
  lightweight test dependencies are unavailable.
- All three worker hooks reject missing credentials with HTTP 401.
- Qwen exact count works through authenticated B1; the child reports 65,536.
- A 78,052-token synthetic input is rejected before inference with HTTP 400,
  approximately 0.49 seconds, rather than reaching llama generation.
- Open WebUI streaming returns separate reasoning and answer fields.
- A real compaction test reduced 6,939 input tokens to 3,049 and correctly
  answered with the oldest-turn facts ORION-47 and 31415 MiB. Total wall time was
  291.9 seconds, including two summaries and the final answer. The final answer
  still contained structured reasoning. This is a functional test with an
  artificially large caller output reservation, not a throughput benchmark.
- Repeating with the final cancellable SSE summary transport reduced 6,939 to
  3,985 input tokens in 185.1 seconds including the final answer. Both original
  facts remained correct; final user-answer reasoning stayed structured.
- Two sequential native `fetch_url` fixture calls followed by a final answer
  passed through Open WebUI. Exact counts equaled inference usage on every turn:
  364, 480 and 546 input tokens. Structured reasoning lengths were 204, 21 and
  66 characters; JSON parsed and no duplicate call was emitted.
- DeepSeek quality: 65,536-token context; exact count and actual streaming usage
  both 20 input tokens. Stream completed in 14.16 seconds after load, with 220
  reasoning characters and the correct answer. Cold load/check took 145.9 seconds.
- Laguna quality: 32,768-token context; exact count and actual streaming usage
  both 58 input tokens. Stream completed in 11.32 seconds after load, with the
  correct answer. Cold load/check took 120.9 seconds. This trivial response did
  not emit reasoning; a separate new Laguna reasoning-quality test is not claimed.
- Intentional client disconnect after the first content token invoked Laguna's
  existing authenticated cancel hook successfully. Final verification showed no
  active lease, no UI tasks, all three models unloaded, 0 MiB VRAM used and 125 W.
- 4 settings tests and 4 web-related Compose policy tests also passed. Total
  across the focused suites: **130 passed, 2 skipped**.
- An original-versus-final image source audit found only the intended three
  Python file changes in each appliance image; unrelated dirty source was not
  accidentally introduced. The independent `open-webui` container was untouched.

An earlier tool probe incorrectly supplied an arbitrary `lookup_fixture` function
under the internal UI identity, with `b1_tools=[]`. The existing security policy
correctly stripped it; the model exhausted that test's output allowance without
a call. The corrected regression uses the existing trusted native web-tool path.
No tool allowlist or security boundary was expanded to make the test pass.

Summaries use B1 streaming internally so cancellation closes the upstream stream
and invokes the existing runtime/lease finalizer. Incomplete streams are rejected.
Rejected summaries are not cached. Reuse also requires the current user task to
match, so a task-focused note cannot be reused for a different question.

Server-owned B1 tool loops have the final exact guard, not an independent
server-side summarizer. Non-UI clients and an irreducibly large current message
or tool batch can still receive an actionable budget error. The complete suite
of every installed alias/tool workflow was not rerun.

The reproduction utility is `deploy/scripts/verify_context_budget_ui.py`, run
inside the existing UI container. It uses existing credentials in memory and
prints only counts, bounded final answers and fixture results, never keys or
full reasoning. `compact` uses a large **request-specific** output reservation
to exercise compaction on a small deterministic history without retuning the
server. No test conversation is persisted to user history.

## Preservation and worker image identities

The new worker images are thin layers over the exact running images. Verified
llama-server SHA-256 values are unchanged:

| Runtime | llama-server SHA-256 |
| --- | --- |
| Qwen | `90a214b884470f49a644db1b4e894f2250639a2cb8698dd59f6e4ead0761ce7b` |
| DeepSeek | `c26957331603d836c37d6a185d0efb50448bca2dd0b3d7d05ca0e6b7937e25b5` |
| Laguna | `0ce7c008d3f359911fefc3c8a22cd811e33a26122a3f79fe7e97759492b333fb` |

New digest-pinned `b1-ai-hub/context-guard` images:

- Qwen `qwen-20260921-v1@sha256:ee0a433fbc7045f4f848d1684b224f90c328b88f6dcd526509d5386adabccded`
- DeepSeek `deepseek-20260921-v1@sha256:1a53100f8efe28cfd2ecbad81cd238a73ceed9edb0e7a015efd656b89523753c`
- Laguna `laguna-20260921-v1@sha256:ba11f573c06af9e21f20ec8518a20030c2cb5cd39c40933119667329c1cda09d`

Model profiles and persistent checksum-attestation caches are not modified.

Final appliance images:

- Control plane `sha256:6d79b9caa8fc54d4a5e99e43f12541177ef8b9b0a4d781fe1e22dd8ce4e768e0`
- Open WebUI `sha256:0f20c506f2f1360ce2b3eaab1584cf2c3e5147fc0ccf064398c1326304a75001`

Machine-readable results, including the failed development probes, are retained
under `/srv/b1-p40-worker/reports/context-budget/20260921/`. Operator-readable
copies are in `$B1_CONTEXT_BACKUP_DIR/`; restricted environment
backups in that directory are not copied into the report directory.

## Rollback

First ensure there are no active UI tasks, inference requests or agent-run leases.
Do not restart a service while unrelated user work is running.

Appliance snapshots on `ai.b1.germering`:
`$B1_CHECKOUT/.codex-stage/context-budget-20260921/before/`.
Original images are tagged `b1-ai-hub-control-plane:context-rollback-20260921`
and `b1-ai-hub-open-webui:context-rollback-20260921`.

Restore only the affected source/config changes from that snapshot (merge rather
than overwrite if later edits exist), retag those images to `:latest`, and recreate
only `control-plane open-webui` with `--no-deps --no-build` using the existing four
production Compose files. Disable the new feature before removing worker hooks.
Restore saved compaction values to enable=false, threshold=80000 and remove the
newly set token_cap/retention rows if a complete policy rollback is desired.

Worker snapshots are under `$B1_CONTEXT_BACKUP_DIR/` on userver:
`worker-compose.before.yaml` and restricted `worker-env.before`. Restore only
the three original image/digest references and Laguna's image environment key,
then recreate only `qwen-router deepseek-router laguna-router` with
`docker compose -f /opt/b1-p40-worker/compose.yaml up -d --no-deps --no-build`.
The original images remain installed. No model download or binary restoration
is necessary; no power-limit command is part of rollback.

## Files from the original deployment

This is a historical deployment record. The separate worker-side context
guard and the original standalone context tests listed below are not part
of this checkout. See the current Compose files for the active build contexts.

- `.env.example`, `compose.yaml`
- `services/control-plane/app/context_budget.py`, `main.py`, `settings.py`
- `deploy/context-guard/Dockerfile`, `entrypoint.py`, `worker_context.py`
- `deploy/open-webui/Dockerfile`, `b1_context_budget.py`, `patch_context_budget.py`
- `deploy/scripts/verify_context_budget_ui.py`
- `tests/unit/test_context_budget.py`, `test_context_budget_routing.py`
- `execplan/b1-context-budget.md`, this report

The deployment itself preserved unrelated worktree changes and did not publish a commit.
