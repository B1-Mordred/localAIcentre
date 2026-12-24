# Open WebUI managed web evidence repair — 2026-09-20

## Scope and causes

This changes B1's shared Open WebUI integration, not any model or inference
profile. Search and page fetching remain enabled by default for compatible
models. Laguna's `laguna_glm_thinking_v8` continues to use B1-managed
`web_search`/`web_fetch`, preserving its structured reasoning compatibility.

Two defects were confirmed in the installed Open WebUI 0.11.0 path:

1. The native tool loop constructed the RAG context with empty `<source>` tags.
   Search results still existed in tool messages, but the RAG instruction told
   the model to use the empty context. The reported conversation had ten
   readable snippets and ten empty citation bodies. This was an inconsistent
   evidence presentation, not a failed search or proof that every model lost
   the underlying tool result.
2. Full-page fetching attempted public DNS resolution and a direct HTTP probe
   from the UI container before invoking the configured Firecrawl loader. The
   UI intentionally has only an internal Docker network. Public DNS failed,
   although the managed Firecrawl service could fetch the same page.

## Changes

Native tool citations now contain escaped readable excerpts, labeled as search
snippets or retrieved excerpts. The index has a 12,000-character total limit
and 2,000-character per-excerpt limit. Original tool messages are retained,
including complete available page text and reasoning/tool-call associations.
Citation IDs remain shared with file sources. Empty evidence does not create
an empty citation body, and explicit fetch failures are not cited as sources.
Tool descriptions distinguish search snippets from actually opened pages.

Only the existing `firecrawl` loader at `http://tool-firecrawl:3002` uses the
managed-fetch path. It avoids impossible UI-side DNS/direct-HTTP preflights.
URL syntax, administrator filter lists, non-HTTP schemes, URL credentials,
confusing characters, nonstandard ports, literal private addresses, and embedded
IPv4 checks are retained or rejected before delegation. Destination DNS and
connection checks occur at the existing mandatory filtered proxy, including
redirect destinations. Other loader endpoints keep upstream validation.

No public egress, new port, Docker capability, secret, or model setting was added.
The UI remains UID 999:999, non-privileged, capability-free, on the `app` network
only, with no published host port. Firecrawl and proxy configuration are unchanged.

## Verification

| Check | Result |
| --- | --- |
| Wrapper unit tests | 42 passed; 2 unrelated migration API tests skipped because local dependencies were unavailable |
| Web-related Compose policy tests | 4 passed |
| Replay of reported saved sources | 10 readable source bodies; formerly 10 empty bodies |
| Installed tool reconstruction | Search/page tool payloads preserved; failed fetch creates no citation |
| SearXNG provider | HTTP 200, 5 results with 5 readable snippets |
| Open WebUI page API: example.com | HTTP 200, 180 readable characters |
| Open WebUI page API: python.org/doc/ | HTTP 200, 3,292 readable characters |
| LAN, loopback and internal hostname fetches | HTTP 400, rejected |
| Public hostname resolving to loopback | HTTP 400, no readable content |
| Public redirect targeting loopback | HTTP 400, no readable content |
| B1-managed web_search | Success, 3 results |
| B1-managed web_fetch: python.org/doc/ | Success, HTTP 200, requested 2,000-character excerpt |
| Live reasoning format selection | Structured reasoning for explicit DeepSeek/Qwen/Laguna capability; strict-provider default unchanged |
| End-to-end streaming DeepSeek-quality loop | Passed: fetch_url and search_web completed, 2 source events, structured reasoning item, final answer with source [1] |

The first `chat-fast` generation probe was blocked by the appliance GPU hardware
admission policy. This is separate from web retrieval, and is not recorded as
a successful model test. No admission/security policy was bypassed to run it.
Not every installed alias has been individually exercised through generation.
The successful DeepSeek request used Open WebUI's authenticated Socket.IO/UI
path, with no explicit web-search feature flag. It named the Beginner's Guide
and Python FAQs from the fetched documentation page and cited source [1].
Wall time was 237.39 seconds including the cold model load; 125 streaming
completion events were observed. Only final text and event counts were inspected;
private reasoning text was not saved in this report. The temporary smoke chat
was not persisted to user history. No Open WebUI tasks remained afterward.
The test-loaded DeepSeek model was cleanly unloaded through B1's authenticated
runtime API after confirming no active request/lease, restoring its initial
unloaded state. Final P40 usage was 0 MiB with the unchanged 125-W limit.

Run local regression checks from the repository root:

```bash
python3 -m unittest discover -s tests/unit -p 'test_open_webui_*py'
python3 -m unittest discover -s tests/unit -p 'test_compose_policy.py' -k web
```

The deployed source and image include these changes; they survive container
restart/recreation and rebuilding from this wrapper. The upstream version was
not upgraded. Both replacements were preceded by an empty active-task check.
The unrelated `open-webui` container was not restarted.

## Deployment and rollback

Production checkout: `$B1_CHECKOUT` on `ai.b1.germering` via LAN.
Final image:
`sha256:7184daa73bd3b2c251fb1089fca777de4352296a1550eb43d1fab044c2f770c3`.
Original image:
`sha256:c1c006e5e149f495412163585f0d0a440e41c2eced785e674258dd93a72e8b12`.
Saved rollback tag: `b1-ai-hub-open-webui:web-evidence-rollback-20260920`.

After checking `/api/tasks` is empty, roll back only Open WebUI:

```bash
cd "${B1_CHECKOUT:?set checkout path}"
cp .codex-stage/web-evidence-20260920/Dockerfile.before deploy/open-webui/Dockerfile
sudo docker tag b1-ai-hub-open-webui:web-evidence-rollback-20260920 b1-ai-hub-open-webui:latest
sudo docker compose -f compose.yaml -f compose.production-localai.yaml \
  -f compose.production-comfyui.yaml -f compose.production-voicebox.yaml \
  up -d --no-deps --no-build open-webui
```

No database or configuration rollback is required. The unused helper files can
remain for inspection. Do not rebuild before restoring the intended Dockerfile.
Verify `https://ai.b1.germering/health` and container health after rollback.

## Files changed

- `deploy/open-webui/Dockerfile`
- `deploy/open-webui/b1_web_evidence.py`
- `deploy/open-webui/patch_web_evidence.py`
- `deploy/open-webui/b1_web_fetch.py`
- `deploy/open-webui/patch_managed_fetch.py`
- `tests/unit/test_open_webui_web_evidence.py`
- `tests/unit/test_open_webui_managed_fetch.py`
- `execplan/openwebui-readable-web-evidence.md`
- `docs/openwebui-web-evidence.md`

Existing reasoning/default-access patches, B1 control plane, model files,
profiles and inference runtimes were not edited. DeepSeek, Qwen and Laguna
profile SHA-256 values match their pre-change values. GPU power limit remains
125 W. No unrelated dirty worktree changes were deployed.
