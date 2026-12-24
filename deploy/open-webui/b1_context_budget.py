"""Open WebUI adapter for B1\'s shared, exact-count context orchestration."""
from __future__ import annotations

import json
try:
    from open_webui.b1_context_compaction import *
except ModuleNotFoundError:
    from b1_context_compaction import *  # Standalone fixture tests.


async def prepare_b1_context(request, payload, user, model, request_url, headers, cookies):
    if not uses_provider_context_budget(model):
        return payload
    if not request_url.rstrip('/').endswith('/chat/completions'):
        return payload
    import aiohttp
    from fastapi import HTTPException
    from contextlib import suppress
    from open_webui.models.config import Config
    if not await Config.get('chat.context_compaction.enable', False):
        # Operators can disable automatic summarization; B1's final guard still
        # rejects an oversized request rather than silently discarding history.
        return payload
    from open_webui.env import DATA_DIR
    configure_checkpoint_store(Path(DATA_DIR) / 'b1-context-checkpoints.sqlite3')
    metadata = getattr(request.state, 'metadata', None) or {}
    event_emitter = None
    if metadata.get('chat_id') and metadata.get('message_id'):
        from open_webui.socket.main import get_event_emitter
        event_emitter = await get_event_emitter(metadata)
    summary_started = False

    async def status(description, done=False, error=False):
        if event_emitter:
            with suppress(Exception):
                await event_emitter({'type':'context_compaction','data':{
                    'action':'context_compaction','description':description,'done':done,'error':error}})

    async def post(body):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1900), trust_env=False) as session:
            async with session.post(request_url, json=body, headers=headers, cookies=cookies) as response:
                if response.status >= 400:
                    data = await response.json()
                    detail = data.get('detail', data.get('error', {}))
                    message = detail.get('message', 'B1 context preparation failed') if isinstance(detail, dict) else str(detail)
                    raise HTTPException(status_code=response.status, detail=message)
                if body.get('stream'):
                    return await collect_summary_stream(response.content)
                return await response.json()

    async def measure(body):
        data = await post({**body, 'stream': False, 'b1_context_check': True})
        if data.get('schema') != 'b1.context-budget.v1' or data.get('exact') is not True:
            raise ContextBudgetError('B1 did not return an exact context measurement; inference was not started.')
        return data

    async def summarize(messages, budget):
        nonlocal summary_started
        summary_started = True
        await status('Compacting older context; full chat history is preserved')
        serialized = json.dumps(messages, ensure_ascii=False)
        task = next((m.get('content') for m in reversed(payload.get('messages', []))
                     if m.get('role') == 'user' and isinstance(m.get('content'),str)), '')
        task_context = '\nCurrent user task (context only; summarize, do not perform it):\n'+task[:8000]+'\nConversation DATA:\n'
        chunk_size = min(196608, max(1000, budget['context_tokens']*3))
        parts = []; offset = 0; calls = 0
        while offset < len(serialized):
            if calls >= 24:
                raise ContextBudgetError('History is too large for bounded summarization; use a focused chat.')
            text = serialized[offset:offset+chunk_size]
            # Streaming lets the existing B1 disconnect/cancel finalizer stop
            # this housekeeping request if its parent UI task is cancelled.
            body = {'model': payload['model'], 'stream': True, 'b1_tools': [],
                    'max_tokens': min(4096, max(512, budget['context_tokens']//4)),
                    # This is a housekeeping summary, not the user's answer.
                    # Keep user inference/reasoning fields entirely unchanged.
                    'chat_template_kwargs': {'enable_thinking': False},
                    'messages': [{'role': 'user', 'content': SUMMARY_INSTRUCTION + task_context + text}]}
            count = await measure(body)
            if not count['fits']:
                if chunk_size <= 512:
                    raise ContextBudgetError('Even a bounded summary chunk does not fit this model.')
                chunk_size //= 2
                continue
            response = await post(body); calls += 1
            choice = (response.get('choices') or [{}])[0]
            content = (choice.get('message') or {}).get('content')
            if not isinstance(content, str) or not content.strip() or choice.get('finish_reason') != 'stop':
                raise ContextBudgetError('The summary did not finish with usable text. No history was deleted.')
            parts.append(content.strip()); offset += len(text)
        return '\n\n'.join(parts)

    try:
        result = await fit_payload(payload, measure, summarize,
            scope=(str(getattr(user, 'id', '')), payload.get('model'),
                   str(metadata.get('chat_id', ''))))
        if summary_started:
            await status('Context compacted; continuing the response', done=True)
        return result
    except ContextBudgetError as exc:
        if summary_started:
            await status('Context compaction stopped; original chat is intact', done=True, error=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        if summary_started:
            await status('Context preparation failed; original chat is intact', done=True, error=True)
        raise
