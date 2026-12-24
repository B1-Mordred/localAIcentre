"""Bounded P40 API workflows. Build from the same immutable manifest used for staging."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).parent
FILES = json.loads((ROOT / "video-weights.json").read_text())["models"]
PIN = {"id": "comfyui-gguf", "commit": "6ea2651e7df66d7585f6ffee804b20e92fb38b8a",
       "repository_url": "https://github.com/city96/ComfyUI-GGUF",
       "dependency_lock_sha256": hashlib.sha256((ROOT / "Dockerfile.video").read_bytes()).hexdigest(),
       "allowed_route_prefixes": []}
ROLES = ["admin", "operator", "creator", "service"]
RUNTIME = "lan-p40-media"


def assets(family, mode):
    names = ["ltx25"] if family == "ltx25" else ["wan22-" + mode, "wan22-aux"]
    for key in names:
        name = f"b1-p40-{key}-comfyui"
        model = FILES[name]
        for f in model["files"]:
            if "/loras/" in f["path"] and mode not in f["path"]:
                continue
            yield name, model, f


def graph(family, mode, alias):
    ltx = family == "ltx25"
    image = mode == "i2v"
    files = [Path(f["path"]).name for _, _, f in assets(family, mode)]
    def file(key):
        match, = [f for f in files if key in f]
        return match
    nodes = {}
    def node(kind, **inputs):
        key = str(len(nodes) + 1)
        nodes[key] = {"class_type": kind, "inputs": inputs}
        return [key, 0]

    clip = node("CLIPLoader", clip_name=file("gemma4" if ltx else "umt5"), type="ltxv" if ltx else "wan", device="cpu")
    pos = node("CLIPTextEncode", clip=clip, text="{{prompt}}")
    neg = node("ConditioningZeroOut", conditioning=pos)
    vae = node("VAELoader", vae_name=file("video-vae" if ltx else "wan_2.1_vae"))
    if image:
        start = node("LoadImage", image="{{source_image_filename}}")
    dims = dict(width="{{width}}", height="{{height}}", length="{{frames}}", batch_size=1)
    if ltx:
        latent = node("EmptyLTXVLatentVideo", **dims)
        if image:
            latent = node("LTXVImgToVideoInplace", vae=vae, image=start, latent=latent, strength=1.0, bypass=False)
        conditioning = node("LTXVConditioning", positive=pos, negative=neg, frame_rate=24)
        audio_vae = node("VAELoader", vae_name=file("audio-vae"))
        empty = node("LTXVEmptyLatentAudio", frames_number="{{frames}}", frame_rate=24, batch_size=1, audio_vae=audio_vae)
        joint = node("LTXVConcatAVLatent", video_latent=latent, audio_latent=empty)
        model = node("UnetLoaderGGUF", unet_name=file(".gguf"))
        guide = node("LTXVDualCFGGuider", model=model, positive=conditioning, negative=[conditioning[0], 1], video_cfg=1.0, audio_cfg=1.0)
        sigmas = node("ManualSigmas", sigmas="1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0")
        sample = node("SamplerCustomAdvanced", noise=node("RandomNoise", noise_seed="{{seed}}"),
                      guider=guide, sampler=node("KSamplerSelect", sampler_name="euler_ancestral"),
                      sigmas=sigmas, latent_image=joint)
        # Decode and export only the video; no audio decoder or audio track.
        latent = node("LTXVSeparateAVLatent", av_latent=sample)
    else:
        if image:
            prep = node("WanImageToVideo", positive=pos, negative=neg, vae=vae, start_image=start, **dims)
            pos, neg, latent = prep, [prep[0], 1], [prep[0], 2]
        else:
            latent = node("EmptyHunyuanLatentVideo", **dims)
        for high in (True, False):
            model = node("UnetLoaderGGUF", unet_name=file("HighNoise" if high else "LowNoise"))
            tuned = node("LoraLoaderModelOnly", model=model, lora_name=file("high_noise" if high else "low_noise"), strength_model=1.0)
            shifted = node("ModelSamplingSD3", model=tuned, shift=5.0)
            latent = node("KSamplerAdvanced", model=shifted, positive=pos, negative=neg,
                          add_noise="enable" if high else "disable", noise_seed="{{seed}}" if high else 0,
                          latent_image=latent, steps=4, cfg=1.0, sampler_name="euler", scheduler="simple",
                          start_at_step=0 if high else 2, end_at_step=2 if high else 4,
                          return_with_leftover_noise="enable" if high else "disable")
    frames = node("VAEDecodeTiled", samples=latent, vae=vae, tile_size=256, overlap=64, temporal_size=32, temporal_overlap=8)
    video = node("CreateVideo", images=frames, fps=24 if ltx else 16)
    node("SaveVideo", video=video, filename_prefix="b1-video/" + alias, format="mp4", **{"format.codec": "h264"})
    return nodes

def workflow(family, mode):
    ltx = family == "ltx25"
    image = mode == "i2v"
    alias = f"{family}-{mode}-p40"
    name = "LTX-2.5 22B Distilled" if ltx else "Wan 2.2 A14B LightX2V 4-step"
    props = {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 1500},
        "width": {"type": "integer", "enum": [384, 512, 640], "default": 384},
        "height": {"type": "integer", "enum": [256, 288, 352], "default": 256},
        "frames": {"type": "integer", "enum": [9, 17, 25, 33], "default": 17},
        "seed": {"type": "integer", "minimum": 0, "maximum": 2147483647, "default": 245},
    }
    if image:
        props["source_image"] = {"type": "string", "contentEncoding": "base64", "contentMediaType": "image/png"}
    values = {k: v["default"] for k, v in props.items() if "default" in v}
    values["prompt"] = "A red ceramic cup on a wooden table, soft sunlight moves across the table, slow camera push in."
    return dict(id=alias, version="1.0.0", model_alias=alias, modality="video",
                operation="image-to-video" if image else "text-to-video",
                display_name=f"{name} · {mode.upper()} · Q5_K_M · P40",
                description="Private B1 video, silent H.264 MP4. " + ("Start from a PNG. " if image else "") + ("24 fps." if ltx else "16 fps."),
                backend_policy="comfyui-only", runtime_policy="any", output_mime_types=["video/mp4"],
                input_schema=dict(type="object", required=list(props), properties=props, additionalProperties=False),
                presets=[dict(id="short-proof", display_name="Short proof", values=values)],
                output_schema={"type":"object","properties":{"videos":{"type":"array","items":{"type":"string"}}}},
                resource_class="p40-24gb", dependencies=[dict(type="runtime", id=RUNTIME), dict(type="model", id=alias),
                dict(type="node", id=PIN["id"], version=PIN["commit"])],
                limits=dict(max_width=640, max_height=352, max_frames=33, max_steps=8 if ltx else 4,
                            max_batch_size=1, max_duration_seconds=3), visibility_roles=ROLES,
                workflow_json=graph(family, mode, alias))

def manifest(family, mode):
    wf = workflow(family, mode)
    files = []
    for name, model, item in assets(family, mode):
        files.append(dict(path=f"comfyui/{name}/{model['revision']}/{item['path']}",
                          sha256=item["sha256"], size_bytes=item["size_bytes"],
                          format=Path(item["path"]).suffix[1:], **({"quantization": "Q5_K_M"} if item["path"].endswith(".gguf") else {})))
    primary = next(assets(family, mode))[1]
    ltx = family == "ltx25"
    return dict(id="b1-" + wf["id"], version="20261224.1", display_name=wf["display_name"],
                description=wf["description"], modality="video", operations=[wf["operation"]],
                source=dict(type="catalog", url="https://huggingface.co/" + primary["repo"],
                            revision=primary["revision"], sha256=files[0]["sha256"]),
                files=files, runtimes=[RUNTIME], preferred_runtime=RUNTIME,
                resource_estimate=dict(vram_gib=21, ram_gib=90 if ltx else 68,
                                       disk_gib=round(sum(f["size_bytes"] for f in files)/2**30, 2),
                                       max_resolution="640x352", max_frames=33),
                license=dict(name=primary["license"], url="https://huggingface.co/" + primary["repo"],
                             acceptance_required=True, redistribution="inference-only",
                             attribution="Lightricks, Google, Unsloth" if ltx else "Wan, QuantStack, LightX2V, Comfy-Org"),
                aliases=[wf["model_alias"]], execution_modes=["hosted-inference"],
                installation_status="available", visibility_roles=ROLES,
                permissions=dict(visible_to=ROLES, installable_by=["admin"], downloadable_by=[], inference_roles=ROLES),
                runtime_adapter_versions={RUNTIME: "p40-media-manager/v0.1.4+comfyui-v0.50.0-cu126-sm61"})


if __name__ == "__main__":
    print(json.dumps([{"manifest": manifest(f, m), "workflow": workflow(f, m)}
                      for f in ("ltx25", "wan22") for m in ("t2v", "i2v")]))
