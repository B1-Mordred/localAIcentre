"""Check large shape viability. Refuse PyTorch's dense N² fallback here."""
import json
from statistics import median

import torch
from torch.nn.attention import SDPBackend, sdpa_kernel
from torch.nn.functional import scaled_dot_product_attention as sdpa

with torch.inference_mode(), sdpa_kernel(SDPBackend.EFFICIENT_ATTENTION):
    assert torch.cuda.get_device_capability() == (6, 1)
    torch.manual_seed(245)
    for count in (11440, 20280, 32760):
        tensors = [torch.randn(1, count, 40, 128, device="cuda", dtype=torch.float16).transpose(1, 2)
                   for _ in range(3)]
        torch.cuda.reset_peak_memory_stats()
        samples = []
        for iteration in range(4):
            start, end = [torch.cuda.Event(enable_timing=True) for _ in range(2)]
            start.record()
            result = sdpa(*(x.float() for x in tensors)).half()
            end.record()
            end.synchronize()
            assert torch.isfinite(result).all().item()
            if iteration:
                samples.append(round(start.elapsed_time(end), 2))
            del result
        print(json.dumps(dict(tokens=count, samples_ms=samples, median_ms=median(samples),
                              peak_alloc_mib=round(torch.cuda.max_memory_allocated() / 2**20, 1))), flush=True)
        del tensors
        torch.cuda.empty_cache()
