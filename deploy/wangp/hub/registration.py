"""Generate reviewable, private B1 registration records. No network or live writes."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import wangp_profile as profile


def check(ok, reason):
    if not ok:
        raise SystemExit("STOP: " + reason)


def digest_data(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_proof(path):
    proof = json.loads(path.read_text())
    utc = datetime.fromisoformat(proof["checked_utc"])
    check(utc.tzinfo and timedelta(0) <= datetime.now(timezone.utc) - utc < timedelta(hours=24),
          "repeat the offline SHA-256 verification before rollout")
    image, = re.findall(r"^    image: (\S+)$", (HERE.parent / "compose.wangp.yaml").read_text(), re.M)
    check(image == proof["image"] and proof["engine"] == profile.ENGINE
          and proof["aliases"] == profile.ALIASES, "wrong engine or image")
    return proof


def records(seed, proof, mode):
    alias = profile.ALIASES[mode]
    current = seed / f"b1-wan22-{mode}-p40.manifest.json"
    check(current.is_file() and not current.is_symlink(), "original private Wan manifest not found")
    original = json.loads(current.read_text())
    target = profile.manifest(mode)
    wf = profile.workflow(mode)
    check(original["id"] == f"b1-wan22-{mode}-p40" and original["installation_status"] == "installed"
          and original["license"] == profile.source_manifest("wan22", mode)["license"]
          and original["operations"] == target["operations"] and original["permissions"] == target["permissions"]
          and original["source"] == target["source"] and original["files"] == target["files"],
          "source or approved weights changed")
    hashes = {"/weights/" + Path(f["path"]).name: f["sha256"] for f in target["files"]}
    combined = {"/weights/" + Path(f["path"]).name: f["sha256"]
                for key in profile.ALIASES for f in profile.manifest(key)["files"]}
    check(len(hashes) == 6 and len(combined) == 10 and proof["sha256"] == combined
          and hashes.items() <= combined.items(), "incomplete worker verification")
    path = seed / (target["id"] + ".manifest.json")
    check(not path.exists() and not path.is_symlink(),
          "target exists; inspect the registration, never overwrite")
    check(target["runtimes"] == [profile.RUNTIME] and wf["model_alias"] == alias
          and target["operations"] == [wf["operation"]]
          and wf["backend_policy"] == "non-comfy-only" and wf["workflow_json"] == {},
          "not a private WanGP workflow")
    check(set(profile.ROLES) == {"admin", "operator", "creator", "service"}
          and not target["permissions"]["downloadable_by"], "role drift")
    target["installation_status"] = "installed"
    policy = dict(modality="video", preferred_runtime=profile.RUNTIME, enabled=True,
                  status="installed", visibility_roles=wf["visibility_roles"], idle_timeout_seconds=60,
                  notes="Private B1 use only. Wan 2.2 / LightX2V accepted 2026-12-24. WanGP engine " +
                  profile.ENGINE + ". Verified weights and worker: " + digest_data(proof))
    return {target["id"] + ".manifest.json": target, "policy.json": policy,
            "disable.json": {**policy, "enabled": False}, "workflow.json": {"workflow": wf}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=profile.ALIASES, required=True)
    parser.add_argument("seed", type=Path, help="copy of the current installed B1 seed folder")
    parser.add_argument("proof", type=Path, help="check_worker.py --verify-weights output")
    parser.add_argument("staging", type=Path, help="new, private review folder outside the catalog")
    args = parser.parse_args()
    seed = args.seed.resolve(strict=True)
    stage = args.staging.resolve()
    check(not stage.is_relative_to(seed.parent), "never stage in the catalog")
    data = records(seed, read_proof(args.proof), args.mode)
    stage.mkdir(exist_ok=False, mode=0o700)
    for name, value in data.items():
        path = stage / name
        with path.open("x") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
        path.chmod(0o444)
    print("Private records staged for operator review only; nothing published.")


if __name__ == "__main__":
    main()
