import json
from statistics import median
import torch
from torch.nn.functional import scaled_dot_product_attention as sdpa
from torch.nn.attention import SDPBackend, sdpa_kernel
import pascal

def timed(fn):
    torch.cuda.synchronize()
    start, end = [torch.cuda.Event(enable_timing=True) for _ in range(2)]
    start.record()
    result = fn()
    end.record()
    end.synchronize()
    return result, round(start.elapsed_time(end), 2)

def bench(token_count):
    qkv = [torch.randn(1, token_count, 40, 128, device='cuda', dtype=torch.float16).transpose(1,2) for _ in range(3)]
    q, k, v = qkv
    assert pascal.compatible(q,k,v,None,False,0)
    print("tokens", token_count, flush=True)
    ref = sdpa(*qkv)
    torch.cuda.synchronize()
    def math_only(mode):
        with sdpa_kernel(SDPBackend.MATH):
            if mode=="head":
                return torch.cat([sdpa(*(a[:,j:j+1] for a in qkv)) for j in range(40)],dim=1)
            return sdpa(*qkv)
    cases = {
        "sdpa":lambda:sdpa(*qkv),
        "sdpa_float":lambda:sdpa(*(a.float() for a in qkv)).half(),
        "heads_math":lambda:math_only("head"),
        "bmm_128":lambda:pascal.blocked(*qkv,budget=128 << 20),
        "bmm_256":lambda:pascal.blocked(*qkv),
        "bmm_512":lambda:pascal.blocked(*qkv,budget=512 << 20),
    }
    for name, run in cases.items():
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        out = run()
        assert torch.isfinite(out).all().item()
        samples = []
        for i in range(3):
            out, ms = timed(run)
            samples.append(ms)
        delta = (out.float()-ref.float()).abs()
        stats = {"tokens": token_count, "case":name,"samples_ms":samples,"median_ms":median(samples),
                 "max_abs":delta.max().item(),"rms":delta.square().mean().sqrt().item(),
                 "peak_alloc_mib":round(torch.cuda.max_memory_allocated() / 2**20, 1)}
        print(json.dumps(stats),flush=True)
        del out, delta

with torch.inference_mode():
    assert torch.cuda.get_device_capability() == (6,1)
    torch.manual_seed(245)
    for count in (1920,7920):
        bench(count)
