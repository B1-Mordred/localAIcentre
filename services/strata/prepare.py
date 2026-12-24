"""One-time, offline conversion of the pinned Compact pack. Run with Strata's bundled Python."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

CONTROL = Path("/opt/strata/control")
ENGINE = Path("/opt/strata/engine")
OUT = Path("/prepared")
sys.path.insert(0, str(CONTROL))
import setup
from strata_control import engine_component, qwen4_family as family


def main():
    component = engine_component.read_manifest_any(ENGINE)
    if engine_component.verify_signature(component) != "verified":
        raise RuntimeError("unverified engine")
    engine_component.verify(component, full=True)
    metadata = json.loads(Path(__file__).with_name("compact.manifest.json").read_text())
    weights = Path("/srv/b1-ai-hub/models") / metadata["id"] / metadata["version"]
    paths = {}
    for entry in metadata["files"]:
        path = weights / entry["path"]
        if path.stat().st_size != entry["size_bytes"] or path.is_symlink():
            raise ValueError(f"Bad file: {path.name}")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError(f"Bad digest: {path.name}")
        paths[path.name] = path

    build = "Compact"
    model = paths["Qwen4-35B-A3B-Compact-v3.strata"]
    ple = paths["Qwen4-35B-A3B-PLE-Q4.gguf"]
    draft = paths["Qwen4-35B-A3B-MTP-ptq-e45bb9529f2e.strata"]
    target = family.main_paths(OUT, build)
    result = setup.qwen4_main_prepare(
        target, model, ple, {key: paths[key] for key in family.TOKENIZER_FILES}, draft, build=build
    )
    if not result["ok"]:
        raise RuntimeError(result.get("message") or "Compact conversion failed")
    if not result["mtp_ok"]:
        raise RuntimeError("draft conversion failed")

    config = compact_profile(metadata, target, ple, build)
    tmp = OUT / "compact.json.tmp"
    tmp.write_text(json.dumps(config, indent=2) + "\n")
    tmp.replace(OUT / "compact.json")


def compact_profile(metadata, target, ple, build="Compact"):
    """B1's single 32K profile; keep the entire KV on device, not a smaller streamed window."""
    ctx = metadata["resource_estimate"]["context_tokens"]
    if ctx != 32768:
        raise ValueError("unexpected Compact context size")
    args = family.main_engine_args(target, ple, ctx=ctx, kv="int8", build=build, backend="cuda")
    args.remove("--kv-grow")
    # Reserve space for transient long-prompt buffers in addition to the 1 GiB target.
    args[args.index("--prefill") + 1] = "512"
    args += ["--vram-reserve-mib", "1920", "--ram-keep-gib", "6", "--pool-workers", "5"]
    return {
        "exe": str(ENGINE / "strata"), "lib_dirs": [str(ENGINE)], "cwd": str(CONTROL),
        "args": args, "tokenizer": str(target["pack"] / "tokenizer"),
        "model_name": metadata["id"], "arch": family.ARCH, "port": 8765,
        "host": "127.0.0.1", "drafting": "off", "log": "/tmp/strata.log",
        "env": {**family.MAIN_ENV, "STRATA_PREFILL_LM_MARGIN_MIB": "1088",
                "STRATA_KV_AUTO_RESIDENT": "0"}, **family.effort_keys("off"),
        family.MTP_CONFIG_KEY: str(target["mtp_rt"]), family.MTP_MODE_KEY: "off",
        family.MTP_SPEC_CONFIG_KEY: 2,
    }


if __name__ == "__main__":
    main()
