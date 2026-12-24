# Deliver readable web evidence to every supported chat model

This ExecPlan is a living document. Keep Progress, Surprises & Discoveries,
Decision Log, and Outcomes & Retrospective current.

## Purpose / Big Picture


Open WebUI must give B1 chat models readable search snippets and fetched page
text, not a RAG instruction block containing only empty citation markers. Users
should be able to search and open public pages without enabling tools manually.
Preserve the existing Laguna managed-web fallback, authentication, filtered
network access, structured reasoning, and scheduler control.

## Progress


- [x] (2026-09-20 16:25Z) Reproduced the reported saved conversation: ten nonempty search snippets become ten empty source tags in the installed native-tool formatter.
- [x] (2026-09-20 16:25Z) Inventoried local/remote dirty worktrees, pinned Open WebUI image, tool implementations, and inactive GPU lease. No unrelated changes will be deployed.
- [x] (2026-09-20 16:34Z) Implement bounded readable tool evidence and explicit empty-fetch errors in the existing wrapper image.
- [x] (2026-09-20 16:34Z) Run regression tests: 35 passed, 2 unrelated migration API tests skipped for missing local dependencies; reasoning/Laguna routing tests pass.
- [x] (2026-09-20 16:35Z) Build only Open WebUI, verify no active chats before both replacements, deploy with saved rollback image. Final image is healthy, UID 999:999, capabilities dropped, app network only, no host ports.
- [x] (2026-09-20 16:39Z) Public search/fetch and source replay pass. 42 wrapper tests pass, 2 unrelated migration API tests skipped; 4 web Compose policy tests pass. B1-managed search/fetch also pass.
- [x] (2026-09-20 16:43Z) Verify real search/fetch, source formatting, and authenticated streaming UI behavior. DeepSeek-quality completed fetch_url plus search_web and cited the fetched page; 237.39 seconds including cold load, 125 completion events. Changes are built into the deployed image/source, not transient container edits.
- [x] (2026-09-20 16:43Z) Restore the smoke-loaded DeepSeek to its pre-test unloaded state via B1, after confirming no active request/lease. P40 free again (0 MiB used), power limit 125 W.

## Surprises & Discoveries


- Open WebUI 0.11.0 deliberately calls get_source_context with include_content=False for native tools. Tool messages retain snippets, but the RAG prompt directs models to the empty context. The reported Qwen response follows this contradictory presentation.
- Native fetch_url returns an empty string on silent loader failure. It should instead return an explicit tool error, which existing citation extraction excludes.
- Live public-page API check found a second confirmed defect: get_content_from_url calls local DNS validation and a direct HTTP probe before Firecrawl. The UI has only an internal network, so example.com fails with socket.gaierror before reaching Firecrawl. The same request directly to the managed Firecrawl succeeds (180 readable characters); a LAN target fails.
- Current native web access is enabled for compatible models; Laguna's laguna_glm_thinking_v8 uses B1-managed search/fetch to preserve reasoning. Older notes about globally disabling native tools are not the live topology.

## Decision Log


- Decision: Patch the pinned Open WebUI wrapper, not model profiles or B1 inference defaults. Date/Author: 2026-09-20, Codex. Rationale: source conversion is shared and causes the reported failure before inference.
- Decision: Include bounded, escaped excerpts with stable citation IDs; preserve complete original tool messages. Identify snippets versus page excerpts and instruct use of fetch_url when page verification is needed. Date/Author: 2026-09-20, Codex. Rationale: readable evidence without unbounded duplication or pretending a snippet is a fetched page.
- Decision: Fail the image build if pinned source anchors drift. Keep existing defaults and reasoning patches unchanged. Date/Author: 2026-09-20, Codex.
- Decision: Add an exact-service-scoped managed fetch path, not public egress for the UI. Only the configured firecrawl engine at http://tool-firecrawl:3002 avoids local DNS/direct probes. URL syntax, filter lists, literal/embedded private-IP checks remain; the existing mandatory Squid proxy checks resolved targets and redirects. Other loaders retain upstream validation. Date/Author: 2026-09-20, Codex.

## Outcomes & Retrospective


The shared evidence and page-fetch defects are repaired and deployed. The
reported source replay, public retrieval, private-address rejection, preserved
tool payloads/reasoning selection, B1 fallback tools, and real DeepSeek UI tool
loop all pass. No model/inference/power/control-plane configuration changed.
Not every alias was individually generated; chat-fast remains subject to an
unrelated appliance GPU admission failure. See docs/openwebui-web-evidence.md
for exact evidence, files, image identifiers, and rollback commands.

## Context and Orientation


Repository /opt/b1-ai-hub-source is on agent/b1-ai-hub-comfyui-runtime at
efacfaa0031b217280aabcf44eb5af107ec629b4 with extensive pre-existing changes.
The LAN appliance ai.b1.germering (<b1-ip>) has checkout
$B1_CHECKOUT. Its b1-ai-hub Compose project builds open-webui
from deploy/open-webui/Dockerfile, pinned to Open WebUI 0.11.0. Caddy exposes
https://ai.b1.germering; Open WebUI calls the authenticated B1 control plane.
Native search_web uses private SearXNG; fetch_url uses private Firecrawl with
filtered public-only egress. Another unrelated open-webui container exists.

## Plan of Work


Add deploy/open-webui/b1_web_evidence.py for bounded citation context and
deploy/open-webui/patch_web_evidence.py for pinned-source integration. Extend
the existing Dockerfile build patch chain. Add focused unit tests under
tests/unit/test_open_webui_web_evidence.py. Avoid changing global RAG templates
or persisted user configuration. Document live evidence and rollback here.
Also add b1_web_fetch.py, patch_managed_fetch.py, and
tests/unit/test_open_webui_managed_fetch.py for the confirmed isolated-network
fetch failure. Preserve the existing proxy, network memberships, and ACLs.

## Concrete Steps


From /opt/b1-ai-hub-source run:

    python3 -m unittest discover -s tests/unit -p 'test_open_webui_*py'

Before deployment compare wrapper file hashes on both hosts. Transfer only the
changed wrapper files to the remote checkout after backing up its Dockerfile.
Use the exact running Compose file set from container labels:

    sudo docker compose -f compose.yaml -f compose.production-localai.yaml -f compose.production-comfyui.yaml -f compose.production-voicebox.yaml build open-webui
    sudo docker compose -f compose.yaml -f compose.production-localai.yaml -f compose.production-comfyui.yaml -f compose.production-voicebox.yaml up -d --no-deps --no-build open-webui

Do not recreate dependencies or the unrelated open-webui container. Check active
tasks immediately before replacement, not only the earlier inactive GPU lease.

## Validation and Acceptance


Test two parallel searches with ten nonempty snippets, URL deduplication and
stable IDs shared with file sources, escaped hostile source text, empty sources,
bounded output, fetched-page excerpts, explicit fetch failure, idempotent
patching and drift rejection. Existing model capability and reasoning tests
must pass. Replay the actual reported stored sources with installed functions
without printing private prompts/reasoning. Search and fetch a public page via
the actual configured providers. Verify a sourced chat response through the
deployed Open WebUI path. Identify any model-specific/live-test limitations
rather than asserting all models were individually tested.

## Idempotence and Recovery


Patchers are idempotent and reject changed upstream anchors. Save the previous
image under b1-ai-hub-open-webui:web-evidence-rollback-20260920 before build.
On failure restore the saved Dockerfile, retag that saved image to
b1-ai-hub-open-webui:latest and recreate only open-webui with --no-build.
No database migration or user settings change is needed. Preserve all model,
benchmark, and service assets. Exact backup path will be recorded before deploy.

## Artifacts and Notes


Original live image: sha256:c1c006e5e149f495412163585f0d0a440e41c2eced785e674258dd93a72e8b12.
Rollback Dockerfile: $B1_CHECKOUT/.codex-stage/web-evidence-20260920/Dockerfile.before.
New image manifest list: sha256:730c7c9e04110baf96e001fa0e2d168be22699958414e39d55a030fab9dc3e7b.
Final image including managed fetch: sha256:7184daa73bd3b2c251fb1089fca777de4352296a1550eb43d1fab044c2f770c3.
Existing wrapper files match between hosts; only Dockerfile and the two new
Python files were transferred. Build applied all pinned-source anchors cleanly.
Reported conversation replay: 10 search results with readable snippets, 10
empty source bodies; no page fetch in that turn. This proves the formatting
contradiction, not a capture of the original inference wire payload.

## Interfaces and Dependencies


Keep search_web(query,count), fetch_url(url), source/document/metadata shapes,
OpenAI tool-call IDs, reasoning_content, and existing citation numbering intact.
Use Python standard library only for the helper and patcher. Pinned-source
changes are made during image build, not by editing a running container.

Plan created 2026-09-20 after live diagnosis; implementation pending.

Plan update 2026-09-20: live fetch exposed an additional isolated-network DNS
preflight failure. Added a scoped managed-loader correction and security tests.
No network, model, or control-plane configuration changed. The first chat-fast
smoke was rejected by the appliance GPU hardware admission policy, unrelated
to retrieval. A DeepSeek-quality smoke is now running through the normal P40
scheduler; do not describe the chat-fast attempt as a passing generation test.

Final update 2026-09-20: the DeepSeek smoke passed, including readable fetched
evidence and citations. Live checks distinguish shared-path coverage from
individual alias generation. All selected changes are deployed; unrelated dirty
worktree changes and the separate non-B1 Open WebUI container are preserved.
