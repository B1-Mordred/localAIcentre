"""Generate the private WanGP alias and Studio workflow without a Comfy graph."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "comfyui"))
from video_profiles import manifest as source_manifest, ROLES

RUNTIME = "lan-p40-wangp"
ENGINE = "57dacc42903f0e7e7bff46c771edf6f232d5a801"
ALIASES = {"i2v": "wangp-wan22-i2v-quality", "t2v": "wangp-wan22-t2v-quality"}
ALIAS = ALIASES["i2v"]


def description(mode):
    label = f"WanGP · Wan 2.2 A14B · {mode.upper()} · Q5_K_M · LightX2V 4-step · P40"
    intro = {"i2v": "Start with a clear PNG (up to 8 MiB), centered crop.",
             "t2v": "Start from a text description, no image. LightX2V 1.1."}[mode]
    return label, ("Powered by WanGP (DeepBeepMeep). Private B1 use. " + intro +
                   " Single plain-text scene, silent MP4 at 16 fps.")


PRESETS = [
    ("short", "Motion proof — 384 × 256 · 17 frames", "384x256", 17),
    ("wide", "Widescreen — 640 × 352 · 33 frames", "640x352", 33),
]


def workflow(mode="i2v"):
    alias = ALIASES[mode]
    label, about = description(mode)
    props = {
        "source_image": {"type": "string", "contentEncoding": "base64", "contentMediaType": "image/png"},
        "prompt": {"type": "string", "minLength": 1, "maxLength": 1500},
        "resolution": {"type": "string", "enum": [p[2] for p in PRESETS], "default": PRESETS[0][2]},
        "frames": {"type": "integer", "enum": [p[3] for p in PRESETS], "default": PRESETS[0][3]},
        "seed": {"type": "integer", "minimum": 0, "maximum": 2147483647, "default": 245},
    }
    if mode == "t2v":
        del props["source_image"]
    presets = [dict(id=key, display_name=title,
                    values=dict(resolution=res, frames=count, seed=245, prompt="A red ceramic cup on a wooden table, soft sunlight moves across the table, slow camera push in."))
               for key, title, res, count in PRESETS]
    return dict(id=alias, version="1.0.0", model_alias=alias, modality="video",
                operation="image-to-video" if mode == "i2v" else "text-to-video",
                display_name=label, description=about, backend_policy="non-comfy-only",
                runtime_policy="any", output_mime_types=["video/mp4"], workflow_json={},
                input_schema=dict(type="object", required=list(props), properties=props, additionalProperties=False),
                presets=presets, output_schema={"type":"object","properties":{"videos":{"type":"array","items":{"type":"string"}}}},
                resource_class="p40-24gb", dependencies=[dict(type="runtime", id=RUNTIME), dict(type="model", id=alias)],
                limits=dict(max_width=640, max_height=352, max_frames=33, max_steps=4, max_batch_size=1,
                            max_duration_seconds=3), visibility_roles=ROLES)


def manifest(mode="i2v"):
    alias = ALIASES[mode]
    label, about = description(mode)
    model = source_manifest("wan22", mode)
    model.update(id="b1-" + alias, aliases=[alias], display_name=label, description=about,
                 preferred_runtime=RUNTIME, runtimes=[RUNTIME], runtime_adapter_versions={RUNTIME: "WanGP/22.02+" + ENGINE[:12]})
    model["license"]["attribution"] += "; powered by WanGP (DeepBeepMeep, Community License 2.0)"
    return model


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "i2v"
    print(json.dumps({"wf": workflow(mode), "model": manifest(mode)}))
