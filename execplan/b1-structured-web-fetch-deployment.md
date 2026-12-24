# Deploy structured managed-web failures to the B1 control plane

This ExecPlan is a living document. The sections `Progress`,
`Surprises & Discoveries`, `Decision Log`, and `Outcomes & Retrospective`
must be kept current while work proceeds.

## Purpose / Big Picture

When a B1-managed model follows a search result whose page is missing or
temporarily unavailable, the tool loop must receive a bounded structured result
instead of the whole B1 request failing with a generic HTTP 500. An operator can
observe the change through the authenticated
`POST /admin/model-tools/web_fetch/execute` endpoint: a missing Python.org page
returns an HTTP 200 tool envelope containing `ok=false`, `status_code=404`, and
`retryable=false`, while a valid page continues to return `ok=true`.

## Progress

- [x] (2026-08-28 10:25Z) Verified the LAN route to `ai.b1.germering` and the exact authorized SSH-key fingerprint.
- [x] (2026-08-28 10:28Z) Inventoried the remote checkout, Compose project, running control-plane image, security settings, and unrelated dirty files.
- [x] (2026-08-28 10:31Z) Reproduced the current missing-page failure as HTTP 500 and the success case as HTTP 200 through the authenticated live endpoint.
- [x] (2026-08-28 17:04Z) Ran all 68 focused model-tool tests in the unchanged pinned production image.
- [x] (2026-08-28 17:04Z) Backed up the two affected remote files and staged byte-verified candidates.
- [x] (2026-08-28 17:05Z) Built and recreated only the `control-plane` Compose service.
- [x] (2026-08-28 17:06Z) Verified structured terminal and transient failures, successful fetches, service health, and unaffected scheduler/model state.
- [x] (2026-08-28 17:07Z) Recorded the previous/current image IDs, retained backups, and exact rollback procedure.

## Surprises & Discoveries

- Observation: The running `main.py` exactly matches the prepared source tree,
  but the running `model_tools.py` still has no exception boundary around tool
  execution.
  Evidence: Remote/container `model_tools.py` SHA-256 is
  `6add36682d67fe4dc65a430ba417a548ec4c842a96872eacdb711d2b89d00c9f`,
  whereas the reviewed candidate is
  `430f7b7f4bff9fe29f94513e2929d0dbb69c67369abffc2da216651f55719d97`.

- Observation: The control plane has no published host port and remains a
  read-only, unprivileged container.
  Evidence: Docker reports `ports={"8000/tcp":null}`, `readonly=true`,
  `privileged=false`, and no added capabilities.

- Observation: A complete hash comparison found no source/container difference
  anywhere else under `services/control-plane/app` before deployment.
  Evidence: The sorted SHA-256 manifests were identical, so rebuilding from the
  dirty operator checkout did not introduce another pending app change.

- Observation: The first local host test invocation reported 68 skipped tests
  because its Python environment lacks the service dependencies.
  Evidence: Re-running the same suite in the pinned production image executed
  all 68 tests in 0.54 seconds and passed. The skipped host run was not used as
  acceptance evidence.

## Decision Log

- Decision: Deploy only `model_tools.py` and its focused unit tests, then rebuild
  only the `control-plane` service.
  Rationale: `main.py` already matches and the remote checkout contains unrelated
  operator work that must remain untouched.
  Date/Author: 2026-08-28 / Codex

- Decision: Keep upstream HTTP status in the tool result but return HTTP 200 from
  the B1 admin execution endpoint.
  Rationale: A missing source is a tool observation that the model can reason
  about, not a control-plane crash; transient status codes remain explicitly
  retryable.
  Date/Author: 2026-08-28 / Codex

## Outcomes & Retrospective

The production B1 control plane now returns bounded, actionable tool failures.
The same missing Python.org resource that previously produced HTTP 500 now
returns HTTP 200 with `ok=false`, `error_type=upstream_http`,
`status_code=404`, and `retryable=false`. A deliberately unreachable public
endpoint returns `error_type=transport`, `status_code=0`, and `retryable=true`;
an invalid scheme returns a non-retryable structured 422; and the valid
Python.org fetch still succeeds. The LAN gateway health path returns HTTP 200,
the authenticated model catalog still contains 45 models, and the GPU scheduler
lease remained expired/inactive with the same epoch. Open WebUI's persisted
client policy remains `web_search,web_fetch`. Only the control-plane container
was recreated; worker, model, Open WebUI, LocalAI, Laguna, and GPU state were not
changed.

## Context and Orientation

The production checkout is `$B1_CHECKOUT` on the LAN host
`ai.b1.germering`. It is deployed as Compose project `b1-ai-hub` from
`compose.yaml`, `compose.production-localai.yaml`,
`compose.production-comfyui.yaml`, and `compose.production-voicebox.yaml`.
`services/control-plane/app/model_tools.py` validates URLs and executes
`web_search`, `web_fetch`, and administrator-defined HTTP tools.
`tests/unit/test_model_tools.py` covers that contract. The managed P40 workers,
Laguna, DeepSeek, and their scheduler leases are separate and are not modified.

## Plan of Work

Add a single exception boundary to `ModelToolRegistry.execute`. Convert input
policy errors, upstream HTTP status errors, and transport errors into bounded
dictionaries with `error_type`, `status_code`, and `retryable`. Never include an
upstream response body or a low-level transport message. Add deterministic tests
for a terminal 404 and a transient connect failure. Back up the remote source
files, stage the reviewed pair, run focused tests, build the existing production
Compose service, and recreate only `control-plane`.

## Concrete Steps

Work locally in `/opt/b1-ai-hub-source` and remotely in
`$B1_CHECKOUT`. Run the focused model-tool tests first. Record the
current image ID `sha256:ddb8f11bb65e29ebfae1306652fa4b0ce1d061f025601ca18be6d8933f71411a`.
After staging and reviewing the two-file diff, use the exact production Compose
file set to build and recreate only `control-plane`.

The deployed image is
`sha256:b4bcb0d163a7b20f1792219a0c2857867cbdea8a11814952a838c86915786cea`.
The retained rollback image is
`sha256:ddb8f11bb65e29ebfae1306652fa4b0ce1d061f025601ca18be6d8933f71411a`.

## Validation and Acceptance

All model-tool unit tests must pass. The live missing-page request must return
HTTP 200 with `ok=false`, `error_type=upstream_http`, `status_code=404`, and
`retryable=false`. A transport failure must be structured and retryable without
leaking connection details. A valid Python.org page must remain successful.
`/healthz` and `/v1/models` must remain healthy, the scheduler lease must remain
unchanged or inactive, and no model load is allowed during this deployment.
Docker must still report no published control-plane port, read-only rootfs,
unprivileged mode, and no extra capabilities.

## Idempotence and Recovery

Tests and authenticated fetch probes are safe to repeat. The old source files
are retained under
`$B1_CHECKOUT/.codex-stage/b1-structured-web-fetch-20260828/backup`
and the old image remains locally inspectable. To roll back, install the backed
up `model_tools.py` and `test_model_tools.py` over their source locations, run
`docker tag sha256:ddb8f11bb65e29ebfae1306652fa4b0ce1d061f025601ca18be6d8933f71411a b1-ai-hub-control-plane:latest`,
and run the same four-file Compose command with
`up -d --no-deps --force-recreate control-plane`. Confirm `/healthz` afterward.
Do not restart Open WebUI, LocalAI, Laguna, DeepSeek, or any P40 worker.

## Artifacts and Notes

Pre-change live evidence on 2026-08-28: the missing URL
`https://www.python.org/dev/b1-structured-fetch-missing-20260828` returned HTTP
500 with body `Internal Server Error`; `https://www.python.org/about/` returned
HTTP 200 and title `About Python(TM) | Python.org`.

Post-change evidence: all 68 unit tests passed; the missing URL returned the
structured terminal 404 envelope, the port-81 request returned a structured
retryable transport failure, the invalid `file:` URL returned a structured
non-retryable request failure, and the success case retained HTTP/status 200.
The gateway returned HTTP/2 200 with Caddy security headers. Docker reports
`ports={"8000/tcp":null}`, `readonly=true`, `privileged=false`, and no added
capabilities. No control-plane tracebacks or error-level events appeared during
the validation window.

## Interfaces and Dependencies

The public model-tool schema is unchanged. Failure results add stable fields:
`ok`, `tool`, `error`, `error_type`, `status_code`, and `retryable`. The change
uses the already pinned `httpx` dependency and Python standard library only.

Revision note (2026-08-28): Created after remote inventory and live failure
reproduction; narrowed deployment to the model-tool exception boundary.

Revision note (2026-08-28): Completed after scoped deployment, live tool
acceptance, gateway/security checks, scheduler verification, and rollback
capture.
