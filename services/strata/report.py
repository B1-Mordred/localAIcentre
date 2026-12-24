"""Summarize one manual Compact measurement without mixing different runs or ranking models.

Usage: python3 services/strata/report.py measurements.jsonl samples.jsonl
The sampler must cover the measured requests. Raw requests, responses and keys
are not needed. JSON output contains aggregated cases and annotated raw counters.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics

ALIAS = "qwen4-35b-a3b-strata-compact"
GROUPS = {"first": (0,), "short": (1, 2, 3), "4k": (4, 5, 6), "8k": (7, 8, 9)}


def rows(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def resource_fields(points):
    if len(points) < 2:
        raise ValueError("insufficient resource coverage")
    gaps = [b["utc_s"] - a["utc_s"] for a, b in zip(points, points[1:])]
    if min(gaps) <= 0:
        raise ValueError("samples are not time-ordered")
    if any(p.get("gpu_free_mib") is None or p.get("host_available_mib") is None for p in points):
        raise ValueError("missing GPU or host memory data; cannot verify resource reserve")
    util = [p["gpu_util_pct"] for p in points if p.get("gpu_util_pct") is not None]
    span = points[-1]["utc_s"] - points[0]["utc_s"]
    def delta(key):
        if any(b[key] < a[key] for a, b in zip(points, points[1:])):
            raise ValueError(f"{key} counter reset; check for container restarts")
        return points[-1][key] - points[0][key]
    def high(key):
        return max((p[key] for p in points if p.get(key) is not None), default=None)
    def low(key):
        return min((p[key] for p in points if p.get(key) is not None), default=None)
    return {
        "samples": len(points), "sample_gap_max_s": round(max(gaps), 3),
        "gpu_used_peak_mib": high("gpu_used_mib"), "gpu_free_min_mib": low("gpu_free_mib"),
        "gpu_temp_peak_c": high("gpu_temp_c"), "gpu_power_peak_w": high("gpu_watts"),
        "gpu_util_median_pct": statistics.median(util) if util else None,
        "host_available_min_mib": low("host_available_mib"),
        "host_swap_start_mib": points[0].get("host_swap_used_mib"),
        "host_swap_peak_mib": high("host_swap_used_mib"),
        "host_swap_end_mib": points[-1].get("host_swap_used_mib"),
        "container_peak_mib": high("container_mib"), "anon_peak_mib": high("anon_mib"),
        "file_peak_mib": high("file_mib"), "container_swap_peak_mib": high("swap_mib"),
        "container_cpu_cores_avg": round(delta("cpu_us") / (1e6 * span), 2),
        "cgroup_read_mib": delta("read_mib"), "major_faults": delta("major_faults"),
        "container_oom_kills": delta("oom_kills"),
    }


def summarize(events, samples):
    manifest = json.loads(Path(__file__).with_name("compact.manifest.json").read_text())
    if not samples or "system" not in samples[0] or any("system" in p for p in samples[1:]):
        raise ValueError("expected exactly one sampler session with machine metadata")
    runtime = samples[0]["system"]["strata"]
    if (runtime["model_id"], runtime["revision"]) != (manifest["id"], manifest["version"]):
        raise ValueError("measured model revision does not match the pinned manifest")
    if any(row.get("model") != ALIAS for row in events):
        raise ValueError("unexpected model")
    indices = [i for group in GROUPS.values() for i in group]
    if [(r.get("index"), r.get("event")) for r in events] != [
            (i, phase) for i in indices for phase in ("start", "result")]:
        raise ValueError("expected exactly one complete, ordered ten-request run")
    if len({r.get("prompt_sha256") for r in events[::2]}) != len(indices):
        raise ValueError("duplicate prompts")
    if samples[0]["utc_s"] > events[0]["utc_s"] or samples[-1]["utc_s"] < events[-1]["utc_s"]:
        raise ValueError("start the sampler before measurement and stop it after the last result")
    if any(a["utc_s"] > b["utc_s"] for a, b in zip(events, events[1:])):
        raise ValueError("requests are not time-ordered")
    totals = resource_fields(samples)
    results = []
    issues = []
    if totals["container_oom_kills"]:
        issues.append("container out-of-memory kill during sampling")
    if totals["container_swap_peak_mib"]:
        issues.append("container swap in use during sampling")
    if (totals["host_swap_start_mib"] is not None and
            totals["host_swap_peak_mib"] - totals["host_swap_start_mib"] >= 512):
        issues.append("host swap usage rose by at least 512 MiB (system-wide, not attributable to one process)")
    for start, r in zip(events[::2], events[1::2]):
        i = r["index"]
        if start["case"] != r["case"] or i not in GROUPS[r["case"]]:
            raise ValueError("case mismatch")
        if not (0 <= r["waiting_s"] <= r["acquired_s"] <= r["ttft_s"] <= r["total_s"]):
            raise ValueError("invalid event timing")
        before, end = start["utc_s"], r["utc_s"]
        points = [s for s in samples if before <= s["utc_s"] <= end]
        stats = resource_fields(points)
        engine = r["engine"]
        if engine.get("predicted_per_second") is None:
            issues.append(f"{i}: no engine throughput; use e2e_tps")
        if max(engine.get("cache_n") or 0, r.get("cached_tokens") or 0) > max(10, .02 * r["prompt_tokens"]):
            issues.append(f"{i}: prompt cache reuse")
        if r["completion_tokens"] != 128 or r.get("reasoning_tokens"):
            issues.append(f"{i}: nonstandard output count")
        if max(stats["sample_gap_max_s"], points[0]["utc_s"] - before, end - points[-1]["utc_s"]) > 2:
            issues.append(f"{i}: gap in resource sampling")
        if stats["gpu_free_min_mib"] < 1024 or stats["host_available_min_mib"] < 6144:
            issues.append(f"{i}: observed free memory below reserve target")
        results.append({**r, "start_s": before, "prompt_sha256": start["prompt_sha256"], "resources": stats})

    groups = {}
    for case in GROUPS:
        group = [r for r in results if r["case"] == case]
        medians = {}
        for key in ("prompt_tokens", "completion_tokens", "ttft_s", "acquired_s", "total_s", "e2e_tps",
                    "prompt_per_second", "predicted_per_second", "prompt_ms", "predicted_ms"):
            values = [r.get(key, r["engine"].get(key)) for r in group]
            medians[key] = round(statistics.median(values), 4) if None not in values else None
        groups[case] = {"n": len(group), "median": medians, "ttft_range_s":
                        [min(r["ttft_s"] for r in group), max(r["ttft_s"] for r in group)]}
    return {"schema": "b1.strata-compact.run.v1", "model": ALIAS, "revision": manifest["version"],
            "system": samples[0]["system"],
            "started_utc": datetime.fromtimestamp(events[0]["utc_s"], tz=timezone.utc).isoformat(),
            "client": "Open WebUI container -> B1 Hub /v1/chat/completions, SSE",
            "method": {"stream": True, "temperature": 0, "max_tokens": 128, "tools": [],
                       "first": "check process residency before first request, OS cache not flushed",
                       "ttft_s": "request to first nonblank content delta, includes waiting",
                       "predicted_per_second": "native Strata decode rate", "e2e_tps": "completion tokens / total client time",
                       "cpu": "container CPU cores, not normalized to 100 percent",
                       "memory": "host GPU; container memory includes reclaimable file cache; approximate sampled peaks"},
            "groups": groups, "results": results, "issues": issues, "all_samples": totals}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements")
    parser.add_argument("samples")
    args = parser.parse_args()
    print(json.dumps(summarize(rows(args.measurements), rows(args.samples)), indent=2, allow_nan=False))
