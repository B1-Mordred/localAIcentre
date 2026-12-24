"""Private B1 integration with the WanGP Python API. No Gradio or Deepy server."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import struct
import sys

APP = Path("/opt/WanGP")
WEIGHTS = Path("/weights")
# These two entries are the entire selection interface. No user-defined paths.
MODES = {"i2v": "v1", "t2v": "v1.1"}


def weights(mode):
    version = MODES[mode]
    ggufs = [f"Wan2.2-{mode.upper()}-A14B-{stage}Noise-Q5_K_M.gguf" for stage in ("High", "Low")]
    loras = [f"wan2.2_{mode}_lightx2v_4steps_lora_{version}_{stage}_noise.safetensors"
             for stage in ("high", "low")]
    return ggufs, loras


VAE = "wan_2.1_vae.safetensors"
ENCODER = "umt5_xxl_fp16.safetensors"
SP_SHA = "e3909a67b780650b35cf529ac782ad2b6b26e6d1f849d3fbb6a872905f452458"
CONFIG = {
    "attention_mode": "sdpa", "profile": 3.5,
    "video_profile": 3.5, "image_profile": 4, "audio_profile": 3,
    "text_encoder_quantization": "bf16", "transformer_quantization": "bf16",
    "save_path": "outputs", "compile": "", "save_queue_if_crash": 0, "fit_canvas": 2,
    "video_output_codec": "libx264_8", "video_hardware_encoding": "off",
    "metadata_type": "none", "embed_source_images": False, "background_video_save": False,
    "checkpoints_paths": ["ckpts"], "prevent_power_throttling": False,
    "keep_models_loaded": False, "preload_model_policy": [],
}

def verify(full=False):
    data = json.loads(Path("/opt/b1/video-weights.json").read_text())["models"]
    pins = {Path(f["path"]).name: f for pack in (*MODES, "aux")
            for f in data[f"b1-p40-wan22-{pack}-comfyui"]["files"]}
    names = {name for mode in MODES for group in weights(mode) for name in group}
    for name in sorted(names | {ENCODER, VAE}):
        path = WEIGHTS / name
        if not path.is_file() or os.access(path, os.W_OK) or path.stat().st_size != pins[name]["size_bytes"]:
            raise RuntimeError("model_file_or_mount")
        if full:
            with path.open("rb") as stream:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(8 << 20), b""):
                    digest.update(block)
            if digest.hexdigest() != pins[name]["sha256"]:
                raise RuntimeError("model_hash")
            print("verified", name, digest.hexdigest(), flush=True)


def setup(work, mode):
    ggufs, loras = weights(mode)
    verify()
    root = work / "wan"
    # Keep compiled helpers on the immutable image. The scratch volume is noexec.
    def stage(source, destination):
        if source.endswith(".so"):
            return os.symlink(source, destination)
        return shutil.copy2(source, destination)

    shutil.copytree(APP, root, copy_function=stage)
    os.chdir(root)
    sys.path.insert(0, str(root))
    ckpts = root / "ckpts"
    tokenizer = ckpts / "umt5-xxl"
    shutil.copytree("/opt/b1/tokenizer", tokenizer, dirs_exist_ok=True)
    with (WEIGHTS / ENCODER).open("rb") as stream:
        n, = struct.unpack("<Q", stream.read(8))
        if not 0 < n < 10000000:
            raise RuntimeError("invalid_encoder")
        x, y = json.loads(stream.read(n))["spiece_model"]["data_offsets"]
        if y - x != 4548313:
            raise RuntimeError("invalid_tokenizer_size")
        stream.seek(8 + n + x)
        sp = stream.read(y - x)
    if hashlib.sha256(sp).hexdigest() != SP_SHA:
        raise RuntimeError("invalid_tokenizer")
    (tokenizer / "spiece.model").write_bytes(sp)
    (tokenizer / ENCODER).symlink_to(WEIGHTS / ENCODER)
    (ckpts / "Wan2.1_VAE.safetensors").symlink_to(WEIGHTS / VAE)
    for name in ggufs:
        (ckpts / name).symlink_to(WEIGHTS / name)
    folder = root / "loras" / "wan"
    folder.mkdir(exist_ok=True, parents=True)
    for name in loras:
        (folder / name).symlink_to(WEIGHTS / name)
    (root / "finetunes").mkdir(exist_ok=True)
    definition = json.loads((root / f"defaults/{mode}_2_2.json").read_text())
    definition["model"].update(name=f"B1 Wan 2.2 A14B Q5_K_M {mode.upper()}", URLs=ggufs[:1],
                               URLs2=ggufs[1:], text_encoder_URLs=[ENCODER], auto_quantize=False)
    model = f"b1_wan22_{mode}"
    (root / f"finetunes/{model}.json").write_text(json.dumps(definition))
    (root / "wgp_config.json").write_text(json.dumps(dict(CONFIG, transformer_types=[model])))
    return root


def settings(request, image):
    mode = request["mode"]
    _, loras = weights(mode)
    if (mode == "i2v") != bool(image):
        raise ValueError("wrong_conditioning")
    condition = dict(image_prompt_type="S", image_start=image) if image else dict(image_prompt_type="")
    return dict(model_type=f"b1_wan22_{mode}", prompt=request["prompt"], seed=request["seed"],
                **condition, force_fps=16,
                resolution=request["resolution"], video_length=request["frames"],
                repeat_generation=1, num_inference_steps=4, guidance_scale=1,
                guidance2_scale=1, flow_shift=3, sample_solver="unipc",
                switch_threshold=876, model_switch_phase=1, guidance_phases=2,
                activated_loras=loras, loras_multipliers="1;0 0;1")

def install_pascal_attention():
    """Only expand video self-attention math, not weights, VAE, masks or cross-attention."""
    from shared import attention
    import torch

    default = attention.sdpa_wrapper

    def sdpa(qkv_list, attention_length, attention_mask=None, causal=False,
             softmax_scale=None, dropout_p=0.):
        q, k, v = qkv_list
        if not (attention_mask is None and not causal and not dropout_p and q.is_cuda
                and q.dtype == k.dtype == v.dtype == torch.float16 and q.shape == k.shape == v.shape
                and q.ndim == 4 and q.shape[0] == 1 and q.shape[2:] == (40, 128)
                and q.shape[1] in (1920, 7920) and torch.cuda.get_device_capability(q.device) == (6, 1)):
            return default(qkv_list, attention_length, attention_mask, causal, softmax_scale, dropout_p)
        with torch.autocast(device_type="cuda", enabled=False):
            result = default([a.float() for a in qkv_list], attention_length, softmax_scale=softmax_scale)
        qkv_list.clear()
        sdpa.calls += 1
        return result.half()

    sdpa.calls = 0
    attention.sdpa_wrapper = sdpa
    return sdpa


def install_frame_preview():
    """Forward a clean center-frame estimate, never modify the sampling path.

    The pinned Wan backend previews a strip of four still-noisy latents. Read
    the existing solver's estimate instead. A fresh process runs each job.
    """
    from shared.utils.fm_solvers_unipc import FlowUniPCMultistepScheduler
    import wgp

    preview = wgp.generate_preview
    frame = None
    trace = {"solver": "", "timesteps": [], "estimates": 0}

    step = FlowUniPCMultistepScheduler.step

    def observe(self, model_output, timestep, sample, *args, **kwargs):
        nonlocal frame
        result = step(self, model_output, timestep, sample, *args, **kwargs)
        trace["solver"] = "unipc"
        trace["timesteps"].append(round(float(timestep), 3))
        clean = self.model_outputs[-1] if self.predict_x0 else None
        if clean is not None and clean.ndim == 5 and clean.shape[:2] == (1, 16):
            mid = clean.shape[2] // 2
            frame = clean[0, :, mid:mid+1].detach().float().cpu()
            trace["estimates"] += 1
        return result

    def display(model_type, payload):
        return preview(model_type, frame) if frame is not None else None

    FlowUniPCMultistepScheduler.step = observe
    wgp.generate_preview = display
    return trace


def render(work):
    request = json.loads((work / "request.json").read_text())
    mode = request["mode"]
    root = setup(work, mode)
    from shared.api import init
    session = init(root=root, config_path=root / "wgp_config.json", output_dir=work / "out",
                   cli_args=["--offline", "--attention", "sdpa", "--profile", str(CONFIG["video_profile"]), "--fp16",
                             "--no-prevent-power-throttling"],
                   console_output=False, console_isatty=False)
    from models.wan.wan_handler import family_handler
    # In 57dacc42 the family download manifest includes XLM-CLIP and 2x upscale
    # even for plain 2.2 I2V and T2V. Do not fetch them or give this job extra weights.
    def files(compute, base, model_def=None):
        if base != f"{mode}_2_2":
            raise ValueError("unapproved_architecture")
        return [dict(repoId="DeepBeepMeep/Wan2.1",
                     sourceFolderList=["umt5-xxl", ""],
                     fileList=[["spiece.model", "special_tokens_map.json", "tokenizer.json",
                                "tokenizer_config.json"], ["Wan2.1_VAE.safetensors"]])]
    family_handler.query_model_files = staticmethod(files)
    sdpa = install_pascal_attention()
    trace = install_frame_preview()
    task = settings(request, str(work / "input.png") if mode == "i2v" else None)
    job = session.submit_task(task)
    signal.signal(signal.SIGTERM, lambda *_: job.cancel())
    last = -1
    phase = -1
    order = {"loading_model": 0, "encoding_text": 1, "inference": 2, "decoding": 3, "saving": 4}
    for event in job.events.iter(timeout=0.2):
        data = event.data
        if event.kind == "progress":
            info = {"step": int(data.current_step or 0), "steps": int(data.total_steps or 0),
                    "phase": str(data.phase), "progress": int(data.progress or 0)}
            current = order.get(info["phase"], -1)
            if current < phase or current < 0:
                continue
            phase = current
            last = info["progress"] = max(last, min(info["progress"], 99))
            (work / "progress.tmp").write_text(json.dumps(info))
            (work / "progress.tmp").replace(work / "progress.json")
        elif event.kind == "preview" and data.image is not None:
            img = data.image.convert("RGB")
            img.thumbnail((480, 320))
            img.save(work / "preview.tmp", "JPEG", quality=78)
            (work / "preview.tmp").replace(work / "preview.jpg")
    result = job.result()
    if not result.success or len(result.generated_files) != 1:
        raise RuntimeError("generation_failed")
    path = Path(result.generated_files[0]).resolve(strict=True)
    if not path.is_relative_to(work / "out") or path.suffix != ".mp4":
        raise RuntimeError("unexpected_output")
    (work / "evidence.json").write_text(json.dumps({"fp32_video_sdpa": sdpa.calls, **trace}))
    if trace["solver"] != "unipc" or trace["timesteps"] != [999, 899, 749, 499] or sdpa.calls != 160:
        raise RuntimeError("unqualified_sampler")
    path.replace(work / "output.mp4")


if __name__ == "__main__":
    if sys.argv[1:] == ["verify"]:
        verify(full=True)
    else:
        render(Path(sys.argv[1]).resolve())
