"""Bounded attention for full-length, noncausal Wan video self-attention only."""
import torch


def compatible(q, k, v, mask, causal, dropout):
    return (q.is_cuda and q.device == k.device == v.device and mask is None and not causal and not dropout
            and q.dtype == k.dtype == v.dtype == torch.float16 and q.shape == k.shape == v.shape
            and q.ndim == 4 and q.size(0) == 1 and q.size(-1) == 128 and q.size(-2) >= 1024
            and q.size(1) <= 40 and q.size(-2) <= 20000 and torch.cuda.get_device_capability(q.device) == (6, 1))


def blocked(q, k, v, scale=None, *, budget=256 << 20):
    """Exact softmax over all keys. Partition queries or heads, never the keys."""
    nhead, count, dim = q.shape[1:]
    factor = dim ** -0.5 if scale is None else scale
    heads = min(nhead, max(1, budget // (count * count * 4)))
    rows = min(count, max(1, budget // (count * heads * 4)))
    output = torch.empty_like(q)
    with torch.autocast(device_type="cuda", enabled=False):
        for i in range(0, nhead, heads):
            h = slice(i, i + heads)
            queries = q[0, h].float().contiguous()
            keys = k[0, h].float().contiguous().transpose(1, 2)
            values = v[0, h].float().contiguous()
            for j in range(0, count, rows):
                r = slice(j, j + rows)
                scores = torch.bmm(queries[:, r], keys).mul_(factor)
                weights = torch.softmax(scores, dim=-1)
                del scores
                output[0, h, r].copy_(torch.bmm(weights, values))
                del weights
    return output
