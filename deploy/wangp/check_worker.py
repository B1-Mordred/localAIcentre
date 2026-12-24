"""Offline operator preflight; never starts a service or changes the live config."""
import argparse
import hashlib
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess as sp
import render
import wangp_profile

HERE = Path(__file__).resolve().parent
EXPECTED = {
    "compose.yaml": "277ce551f601f8c8e715b37901eacf286c634c4bd9acd4f3267794ac0b523308",
    "Caddyfile": "4441ecfcf9aa09289fddeab9de634c354ca2bd40db29fe8c2921eef9bb942959",
}


def check(condition, reason):
    if not condition:
        raise SystemExit("STOP: " + reason)


def inspect_project(folder, with_worker):
    cmd = ["docker", "compose", "--project-directory", str(folder), "-f", str(folder / "compose.yaml")]
    if with_worker:
        cmd.extend(["-f", str(HERE / "compose.wangp.yaml")])
    # Never print the resolved Compose project; unrelated services can have secrets.
    return json.loads(sp.check_output(cmd + ["config", "--format", "json"], timeout=20))


def verify_weights(service, expected):
    """Run the exact image's hash verifier offline, excluding the token and GPU."""
    args = ["docker", "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
            "--memory=3g", "--memory-swap=3g", "--pids-limit=64", "--cpus=2",
            "--security-opt=no-new-privileges", "--cap-drop=ALL", "--user=999:999",
            "-e", "NVIDIA_VISIBLE_DEVICES=void"]
    for vol in service["volumes"]:
        if vol["target"] in expected:
            args.extend(["--mount", f'type=bind,source={vol["source"]},target={vol["target"]},readonly'])
    data = sp.check_output(args + [service["image"], "python", "-B", "/opt/b1/render.py", "verify"],
                           timeout=900, text=True)
    verified = {"/weights/" + row.split()[1]: row.split()[2] for row in data.splitlines()
                if row.startswith("verified ") and len(row.split()) == 3}
    check(verified == {name: pin[2] for name, pin in expected.items()}, "weight SHA mismatch")
    return {"checked_utc": datetime.now(timezone.utc).isoformat(), "image": service["image"],
            "engine": wangp_profile.ENGINE, "aliases": wangp_profile.ALIASES, "sha256": verified}


def candidate(folder, proof=None):
    for name, digest in EXPECTED.items():
        check(hashlib.sha256((folder/name).read_bytes()).hexdigest() == digest,
              "base changed; inspect first: " + name)
    baseline = inspect_project(folder, False)
    merged = inspect_project(folder, True)
    service = merged["services"].pop("media-wangp")
    check(merged == baseline, "other services would change")
    check(merged["networks"]["media"]["internal"] and "media" in merged["services"]["gateway"]["networks"],
          "gateway and worker require internal media network")
    check(set(service["networks"]) == {"media"} and not service.get("ports"), "network exposure")
    check(service["read_only"] and not service.get("privileged") and service["cap_drop"] == ["ALL"]
          and not service.get("cap_add") and "no-new-privileges:true" in service["security_opt"]
          and service["user"] == "999:999", "worker privilege changed")
    check(int(service["mem_limit"]) == int(service["memswap_limit"]) == 84 << 30, "memory or swap")
    check(service["pull_policy"] == "never" and re.fullmatch(
          r"b1-ai-hub/wangp-offline:[a-z0-9._-]+@sha256:[a-f0-9]{64}", service["image"]), "image pin")
    revision = sp.check_output(["docker", "image", "inspect", service["image"], "--format",
                                '{{index .Config.Labels "org.opencontainers.image.revision"}}'],
                               text=True, timeout=10).strip()
    check(revision == wangp_profile.ENGINE, "unexpected worker engine")
    pins = json.loads((HERE.parent / "comfyui/video-weights.json").read_text())["models"]
    allowed = {}
    names = {name for mode in render.MODES for group in render.weights(mode) for name in group}
    for part in (*render.MODES, "aux"):
        model = "b1-p40-wan22-" + part + "-comfyui"
        for row in pins[model]["files"]:
            name = Path(row["path"]).name
            if name in names | {render.VAE, render.ENCODER}:
                suffix = Path("models/media/versions/video-v1/comfyui") / model / pins[model]["revision"] / row["path"]
                allowed["/weights/" + name] = (suffix, row["size_bytes"], row["sha256"])
    check(len(allowed) == 10 and len(service["volumes"]) == 11, "unexpected volume count")
    check({v["target"] for v in service["volumes"]} == set(allowed) | {"/run/secrets/runtime_control_token"},
          "missing or duplicated mount")
    for volume in service["volumes"]:
        source = Path(volume["source"])
        target = volume["target"]
        check(volume["read_only"] and source.is_file() and not source.is_symlink() and
              not volume.get("bind", {}).get("create_host_path"), "unsafe mount: " + target)
        if target == "/run/secrets/runtime_control_token":
            check(source.name == "runtime_control_token_media" and source.stat().st_mode & 0o007 == 0,
                  "secret permission")
        else:
            check(target in allowed and source.stat().st_size == allowed[target][1]
                  and source.as_posix().endswith("/" + str(allowed[target][0])),
                  "weight mismatch: " + target)
    live = (folder/"Caddyfile").read_text()
    tag = "handle @allowed {"
    check(live.count(tag) == 1 and "/wangp/" not in live, "gateway route drift")
    if proof:
        result = verify_weights(service, allowed)
        with proof.open("x") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    routes = (HERE / "gateway.caddy").read_text().expandtabs(4).splitlines()
    return live.replace(tag, tag + "\n" + "\n".join("\t\t"+s.replace("    ", "\t") for s in routes) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("--stage-gateway", type=Path, help="write a *new* file for isolated validation only")
    p.add_argument("--verify-weights", type=Path, help="hash the ten mounts in a CPU-only container; new report path")
    opt = p.parse_args()
    output = candidate(opt.project.resolve(strict=True), opt.verify_weights)
    if opt.stage_gateway:
        with opt.stage_gateway.open("x") as f:
            f.write(output)
    print("Preflight passed. No change to services.",
          "Verified all ten SHA-256 values." if opt.verify_weights else "Use --verify-weights before publication.")
