#!/usr/bin/env python3
"""Check pinned prechecks or a neutral fixture through authenticated B1 Gradio."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def native_check() -> dict:
    from facefusion import download, logger, state_manager
    from facefusion.args import apply_args
    from facefusion.program import create_program
    # This separate verification process is intentionally offline. Native
    # prechecks must validate the mounted files, never repair them by download.
    download.ping_static_url = lambda _url: False
    def forbidden(*_args, **_kwargs):
        raise AssertionError("precheck attempted a runtime model download")
    download.conditional_download = forbidden
    args = vars(create_program().parse_args(["run", "--processors", "face_editor", "expression_restorer", "--execution-providers", "cuda"]))
    apply_args(args, state_manager.init_item)
    logger.init("error")
    from facefusion.processors.modules.face_editor import core as editor
    from facefusion.processors.modules.expression_restorer import core as restorer
    result = {"face_editor_precheck": editor.pre_check(), "expression_restorer_precheck": restorer.pre_check()}
    assert all(result.values()), "native LivePortrait precheck failed"
    return result


def api_check(endpoint: str, fixture: Path) -> dict:
    endpoint = endpoint.rstrip("/")
    token = os.environ["B1_FACEFUSION_SMOKE_AUTH_TOKEN"]
    origin = urlparse(endpoint)
    assert origin.scheme == "https", "B1 endpoint must use verified HTTPS"
    session = uuid.uuid4().hex
    headers = {"Authorization": f"Bearer {token}", "Origin": endpoint}
    def request(path, data=None, content_type="application/json"):
        return urlopen(Request(endpoint + path, data=data, headers={**headers, "Content-Type": content_type}), timeout=180)
    def json_request(path, payload=None):
        with request(path, json.dumps(payload).encode() if payload is not None else None) as response:
            return json.load(response)
    def call(name, data):
        # The pinned Gradio simple-call GET uses event_id as its queue key;
        # supplying a separate session_hash would make that GET return 404.
        event = json_request(f"/gradio_api/call/{name}", {"data": data})["event_id"]
        event_type = ""
        deadline = time.monotonic() + 180
        with request(f"/gradio_api/call/{name}/{event}") as response:
            for raw_line in response:
                if time.monotonic() > deadline:
                    raise TimeoutError("Gradio call timed out")
                line = raw_line.decode().strip()
                if line.startswith("event:"):
                    event_type = line[6:].strip()
                elif line.startswith("data:") and event_type == "error":
                    raise RuntimeError(f"Gradio {name} failed")
                elif line.startswith("data:") and event_type == "complete":
                    return json.loads(line[5:])
        raise RuntimeError(f"Gradio {name} stream ended without completion")
    json_request("/b1/facefusion/session/heartbeat", {})
    config = json_request("/config")
    components = {c["id"]: c for c in config["components"]}
    def component(label, kind):
        return next(c["id"] for c in config["components"] if c["type"] == kind and c["props"].get("label", "").upper() == label)
    def event_with_inputs(ids):
        return next(d["api_name"] for d in config["dependencies"] if d["inputs"] == ids and d["api_name"])
    processors = component("PROCESSORS", "checkboxgroup")
    selection = call(event_with_inputs([processors]), [["face_editor", "expression_restorer"]])
    assert selection[0].get("value") == ["face_editor", "expression_restorer"], "processor selection rejected"
    boundary = "b1-neutral-" + uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="neutral-liveportrait-fixture.jpg"\r\n'
            'Content-Type: image/jpeg\r\n\r\n').encode() + fixture.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    with request("/gradio_api/upload", body, f"multipart/form-data; boundary={boundary}") as response:
        uploaded = json.load(response)[0]
    target = component("TARGET", "file")
    call(event_with_inputs([target]), [{"path": uploaded, "orig_name": "neutral-liveportrait-fixture.jpg", "meta": {"_type": "gradio.FileData"}}])
    output_path = component("OUTPUT PATH", "textbox")
    call(event_with_inputs([output_path]), [f"/data/output/liveportrait-smoke-{session}.jpg"])
    run = next(d["api_name"] for d in config["dependencies"] if d["api_name"] == "run" and len(d["outputs"]) == 4)
    started = time.monotonic()
    outputs = call(run, [])
    result = outputs[2].get("value")
    assert isinstance(result, dict) and result.get("url"), "no Gradio image output"
    output_url = result["url"]
    assert urlparse(output_url).netloc == origin.netloc, "output URL bypasses the B1 gateway"
    with urlopen(Request(output_url, headers=headers), timeout=30) as response:
        contents = response.read()
        assert response.status == 200
    assert contents.startswith(b"\xff\xd8"), "output is not JPEG"
    json_request("/b1/facefusion/session/heartbeat", {})
    return {"processors": ["face_editor", "expression_restorer"], "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
            "output_sha256": hashlib.sha256(contents).hexdigest(), "output_bytes": len(contents),
            "processing_wall_seconds": round(time.monotonic() - started, 3), "authenticated_output_fetch": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--endpoint", default="https://facefusion.ai.b1.germering")
    parser.add_argument("--neutral-fixture", type=Path)
    args = parser.parse_args()
    if args.native:
        result = native_check()
    else:
        if args.neutral_fixture is None:
            parser.error("provide an explicitly reviewed --neutral-fixture")
        result = api_check(args.endpoint, args.neutral_fixture)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
