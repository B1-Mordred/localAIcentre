"""Measure only B1 Strata Compact via the ordinary Open WebUI service -> Hub route.

Run from the repo: docker compose exec -T open-webui python -Bu - < services/strata/measure.py
For a cold run check first that the Strata process is not resident. No model switching,
administrative key, WebUI chat persistence, benchmark ranking, or other model is used.
One JSON line per request; only counters, never credentials, messages or generated text.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import time
import uuid

import httpx

MODEL = "qwen4-35b-a3b-strata-compact"
WINDOW = 32768
TOPICS = ("Alm", "Küste", "Wald", "Wiese", "Tal", "Fluss", "Bucht", "Insel", "Kliff", "Weinberg")
PROMPTS = (("first", 0),) + (("short", 0),) * 3 + (("4k", 3900),) * 3 + (("8k", 7744),) * 3
OUTPUT = 128
METRICS = ("cache_n", "prompt_n", "prompt_ms", "prompt_per_second", "predicted_n",
           "predicted_ms", "predicted_per_second", "draft_n", "draft_n_accepted")


def report(**row):
    print(json.dumps({"utc_s": round(time.time(), 3), "model": MODEL, **row}), flush=True)


def body(content):
    return {"model": MODEL, "messages": [{"role": "user", "content": content}],
            "max_tokens": OUTPUT, "temperature": 0, "b1_tools": [], "stream": True}


def headers():
    return {os.environ["FORWARD_SESSION_INFO_HEADER_CHAT_ID"]: "b1-compact-perf-" + uuid.uuid4().hex}


def count(client, content):
    r = client.post("chat/completions", json={**body(content), "stream": False,
                    "b1_context_check": True}, headers=headers())
    r.raise_for_status()
    b = r.json()
    if not b.get("exact") or b.get("context_tokens") != WINDOW:
        raise RuntimeError(f"expected exact {WINDOW}-token measurement")
    return b["n_prompt_tokens"]


def prompt(client, i, target):
    task = ("Schreibe einen zusammenhängenden Reisebericht mit mindestens 500 Wörtern "
            "auf Deutsch über diesen Ort. Beginne direkt mit der ersten Beobachtung.")
    if not target:
        return TOPICS[i] + ". " + task
    # Size real input using this revision's chat template, outside the measured stream.
    rng = random.Random(717 + i)
    words = ("wind stone river lake tree white grey green blue yellow black night sand quiet"
             " clear warm cold bright cloud wall field rain light wind hill road water snow").split()
    notes = [" ".join(rng.choices(words, k=32)) for _ in range(250)]
    text = "\n".join(notes)
    head = TOPICS[i] + ". Notizen in Stichworten für den Bericht:\n"
    tail = "\nEnde der Notizen. " + task
    limit = min(len(text), 4 * target)
    for _ in range(8):
        content = head + text[:limit] + tail
        actual = count(client, content)
        if abs(actual - target) <= 5:
            return content
        limit = min(len(text), round(limit * target / actual))
    raise RuntimeError(f"prompt sizing failed for {target}, last count {actual}")


def measure(client, content):
    events = []
    first = last = None
    usage = {}
    timings = {}
    finished = None
    done = False
    started = time.monotonic()
    with client.stream("POST", "chat/completions", json=body(content), headers=headers()) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                break
            msg = json.loads(data)
            elapsed = time.monotonic() - started
            if msg.get("error"):
                raise RuntimeError(f"Hub SSE error: {msg['error'].get('type')} {msg['error'].get('code')}")
            evt = msg.get("event") or {}
            if evt.get("type") == "status":
                events.append((evt["data"]["description"], evt["data"]["done"], round(elapsed, 4)))
            if msg.get("usage"):
                usage = msg["usage"]
            if msg.get("timings"):
                timings = {k: v for k, v in msg["timings"].items() if k in METRICS and type(v) in (float, int)}
            for choice in msg.get("choices") or []:
                if ((choice.get("delta") or {}).get("content") or "").strip():
                    if first is None:
                        first = elapsed
                    last = elapsed
                finished = choice.get("finish_reason") or finished
    end = time.monotonic() - started
    if not done or first is None or finished not in ("length", "stop") or not usage.get("completion_tokens"):
        raise RuntimeError(f"incomplete SSE: done={done}, visible={first is not None}, finish={finished}, usage={bool(usage)}")
    if [(desc, flag) for desc, flag, _ in events] != [
            ("Waiting for the B1 worker", False), ("B1 worker acquired", True)]:
        raise RuntimeError("expected B1 waiting / acquired phases")
    tokens = int(usage["completion_tokens"])
    return dict(waiting_s=events[0][2], acquired_s=events[1][2], ttft_s=round(first, 4),
                last_content_s=round(last, 4), total_s=round(end, 4), finish=finished,
                prompt_tokens=usage["prompt_tokens"], completion_tokens=tokens,
                cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                e2e_tps=round(tokens / end, 3), engine=timings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", type=int, choices=range(len(PROMPTS)))
    selected = parser.parse_args().cases or range(len(PROMPTS))
    base = os.environ["B1_OPEN_WEBUI_API_BASE_URL"].rstrip("/") + "/"
    key = Path(os.environ["B1_OPEN_WEBUI_API_KEY_FILE"]).read_text().strip()
    with httpx.Client(base_url=base, headers={"Authorization": "Bearer " + key},
                      timeout=httpx.Timeout(900, connect=6), trust_env=False) as client:
        r = client.get("models")
        r.raise_for_status()
        found = [m for m in r.json()["data"] if m["id"] == MODEL]
        if len(found) != 1 or found[0].get("b1_inference_host") != "B1":
            raise RuntimeError("Compact is not available on B1")
        if (found[0].get("b1_context_budget") or {}).get("context_tokens") != WINDOW:
            raise RuntimeError(f"expected a {WINDOW}-token Compact alias")
        for i in selected:
            case, target = PROMPTS[i]
            content = prompt(client, i, target)
            report(event="start", case=case, index=i, prompt_sha256=hashlib.sha256(content.encode()).hexdigest())
            result = measure(client, content)
            report(event="result", case=case, index=i, **result)
            if target and abs(result["prompt_tokens"] - target) > 5:
                raise RuntimeError("prompt count differs from target")


if __name__ == "__main__":
    main()
