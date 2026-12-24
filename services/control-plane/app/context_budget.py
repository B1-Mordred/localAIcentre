"""Shared context arithmetic. A reserve is not a server-side reasoning limit."""
from __future__ import annotations

import math

MANAGED_CONTEXT_RUNTIMES = frozenset({'strata', 'lan-qwen-worker', 'lan-deepseek-worker', 'lan-localai-worker'})


def context_budget(context_tokens: int, prompt_tokens: int, payload: dict) -> dict:
    if type(context_tokens) is not int or context_tokens < 512:
        raise ValueError('invalid runtime context size')
    if type(prompt_tokens) is not int or prompt_tokens < 0:
        raise ValueError('invalid prompt token count')
    limits = []
    for key in ('max_tokens', 'max_completion_tokens', 'n_predict'):
        value = payload.get(key)
        if value is None or value == -1 and type(value) is int:
            continue
        if type(value) is not int or value < 1:
            raise ValueError(f'{key} must be a positive integer or -1')
        limits.append(value)
    if len(set(limits)) > 1:
        raise ValueError('conflicting output token limits')
    reserve = limits[0] if limits else min(8192, max(1024, context_tokens // 4))
    input_limit = max(0, context_tokens - reserve - 256)
    trigger = min(input_limit, math.floor(context_tokens * 0.72))
    target = max(0, min(math.floor(context_tokens * 0.55), math.floor(trigger * 0.8)))
    return {
        'schema': 'b1.context-budget.v1', 'context_tokens': context_tokens,
        'n_prompt_tokens': prompt_tokens, 'generation_reserve_tokens': reserve,
        'explicit_output_limit': bool(limits), 'margin_tokens': 256,
        'input_limit_tokens': input_limit, 'trigger_tokens': trigger,
        'target_tokens': target, 'fits': prompt_tokens <= input_limit,
        'needs_compaction': prompt_tokens > trigger,
        'remaining_tokens': max(0, context_tokens - prompt_tokens),
        'exact': True,
    }


def context_error(budget: dict) -> dict:
    return {'error': {
        'code': 'context_budget_exceeded', 'type': 'context_budget_error',
        'message': (f"This request needs {budget['n_prompt_tokens']} input tokens, "
                    f"but the {budget['context_tokens']}-token model window leaves "
                    f"{budget['input_limit_tokens']} for input after reserving generation space. "
                    'Compact older history or retrieve smaller source excerpts; '
                    'do not retry the unchanged request.'),
        **budget,
    }}
