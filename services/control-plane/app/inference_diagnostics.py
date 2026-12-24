"""Bounded request timing and engine-reported counters; no content persistence."""
import asyncio
import contextvars
from collections import deque, OrderedDict
from datetime import UTC, datetime
from functools import wraps
import hashlib
import json
import math
import time
import uuid

CURRENT = contextvars.ContextVar('b1_request_timing', default=None)
RECENT = deque(maxlen=256)
PREFIXES = OrderedDict()


def engine_counters(record, body):
    if not isinstance(body, dict):
        return
    usage, timings = body.get('usage') or {}, body.get('timings') or {}
    if not isinstance(usage, dict) or not isinstance(timings, dict):
        return
    fields = {'prompt_tokens': usage.get('prompt_tokens'), 'output_tokens': usage.get('completion_tokens'),
        'prompt_evaluated_tokens': timings.get('prompt_n'), 'prompt_ms': timings.get('prompt_ms'),
        'decode_tokens': timings.get('predicted_n'), 'decode_ms': timings.get('predicted_ms'),
        'prompt_tokens_per_second': timings.get('prompt_per_second'),
        'decode_tokens_per_second': timings.get('predicted_per_second')}
    for detail, field, output in [('prompt_tokens_details','cached_tokens','cached_prompt_tokens'),
                                 ('completion_tokens_details','reasoning_tokens','reasoning_tokens')]:
        if isinstance(usage.get(detail), dict):
            fields[output] = usage[detail].get(field)
    for key, value in fields.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
            record['engine'][key] = value
    # Missing cache counters stay absent, never estimated from elapsed time.


def timed(stage):
    def decorate(fn):
        @wraps(fn)
        async def call(*args, **kwargs):
            record, started = CURRENT.get(), time.monotonic()
            try:
                return await fn(*args, **kwargs)
            finally:
                if record is not None:
                    values = record['stages_ms']
                    values[stage] = round(values.get(stage, 0)+(time.monotonic()-started)*1000, 3)
        return call
    return decorate


class StreamCounters:
    def __init__(self, record, started):
        self.record, self.started, self.buffer = record, started, b''

    def feed(self, chunk):
        self.buffer += chunk.encode() if isinstance(chunk, str) else chunk
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            if len(line) > 262144 or not line.startswith(b'data: '):
                continue
            if line.strip() == b'data: [DONE]':
                self.record['stream_completed'] = True
                continue
            try:
                body = json.loads(line[6:])
            except (ValueError, UnicodeError):
                continue
            engine_counters(self.record, body)
            if not isinstance(body, dict):
                continue
            for choice in body.get('choices') or []:
                delta = choice.get('delta') if isinstance(choice, dict) else None
                if isinstance(delta, dict) and any(delta.get(k) for k in ('content','reasoning_content','tool_calls')):
                    if self.record['ttft_ms'] is None:
                        self.record['ttft_ms'] = round((time.monotonic()-self.started)*1000, 3)
        if len(self.buffer) > 262144:
            self.buffer = b''


def observe(fn):
    @wraps(fn)
    async def call(path, payload, resolution, operation, *args, **kwargs):
        if path != '/v1/chat/completions':
            return await fn(path, payload, resolution, operation, *args, **kwargs)
        started = time.monotonic()
        record = {'id': uuid.uuid4().hex, 'at': datetime.now(UTC).isoformat(),
            'runtime': resolution.runtime, 'model': resolution.public_alias,
            'stream': bool(payload.get('stream')), 'stages_ms': {}, 'engine': {},
            'ttft_ms': None, 'http_status': None, 'outcome': 'error', 'prefix_changed': None}
        scope = kwargs.get('shared_lease_owner')
        if scope:
            stable = {'messages': [m for m in payload.get('messages', []) if isinstance(m, dict) and m.get('role') in ('system','developer')],
                      'tools': payload.get('tools'), 'tool_choice': payload.get('tool_choice')}
            digest = hashlib.sha256(json.dumps(stable, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            key = (scope, resolution.resolved_model_version)
            if key in PREFIXES:
                record['prefix_changed'] = PREFIXES[key] != digest
            PREFIXES[key] = digest
            PREFIXES.move_to_end(key)
            while len(PREFIXES) > 256:
                PREFIXES.popitem(last=False)
        token, streamed = CURRENT.set(record), False
        def finish():
            record['wall_ms'] = round((time.monotonic()-started)*1000, 3)
            RECENT.append(record)
        try:
            response = await fn(path, payload, resolution, operation, *args, **kwargs)
            if response is None:
                return response
            record['http_status'] = response.status_code
            response.headers['X-B1-Request-Trace'] = record['id']
            if hasattr(response, 'body_iterator'):
                original = response.body_iterator
                async def chunks():
                    reader = StreamCounters(record, started)
                    try:
                        while True:
                            # Different ASGI tasks may request successive chunks.
                            # Never carry a ContextVar token across a yield.
                            stream_token = CURRENT.set(record)
                            try:
                                chunk = await anext(original)
                            except StopAsyncIteration:
                                break
                            finally:
                                CURRENT.reset(stream_token)
                            reader.feed(chunk)
                            yield chunk
                        record['outcome'] = 'completed' if record.get('stream_completed') else 'incomplete'
                    except (asyncio.CancelledError, GeneratorExit):
                        record['outcome'] = 'cancelled'
                        raise
                    finally:
                        reader.buffer = b''
                        close = getattr(original, 'aclose', None)
                        try:
                            if close is not None:
                                await close()
                        finally:
                            finish()
                response.body_iterator = chunks()
                streamed = True
            else:
                try:
                    engine_counters(record, json.loads(response.body))
                except (ValueError, TypeError, AttributeError):
                    pass
                record['outcome'] = 'completed' if response.status_code < 400 else 'http_error'
            return response
        finally:
            CURRENT.reset(token)
            if not streamed:
                finish()
    return call
