"""Verify the paired B1 patch before a manually authorized rollout (or rollback)."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess as sp

HERE = Path(__file__).resolve().parent

# Read-only preflight: exact image pins, live module hashes and restart race.
SERVICES = {"control-plane": "Dockerfile.control-plane", "media-studio": "Dockerfile.studio"}
FORMAT = ("{{.Id}} {{.Image}} {{.State.Running}} {{.State.Health.Status}} "
          '{{index .Config.Labels "com.docker.compose.project"}} '
          '{{index .Config.Labels "com.docker.compose.service"}} {{.State.StartedAt}}')


def docker(*args):
    return sp.check_output(["docker", *args], text=True, timeout=15).strip()


def running_bases():
    result = {}
    for service, recipe in SERVICES.items():
        pin, = re.findall(r"^ARG \w+_BASE=\S+@(sha256:[a-f0-9]{64})$",
                          (HERE / recipe).read_text(), re.M)
        ident = "b1-ai-hub-" + service + "-1"
        row = docker("inspect", "--format", FORMAT, ident).split()
        if (len(row) != 7 or not re.fullmatch(r"[a-f0-9]{64}", row[0])
                or row[1:6] != [pin, "true", "healthy", "b1-ai-hub", service]):
            raise SystemExit("STOP: unexpected live image, service or health: " + service)
        result[service] = (row[0], row[6])
    return result


def check_running():
    before = running_bases()
    locks = json.loads((HERE / "paths.json").read_text())
    expected = {"/app/app/" + Path(f).name: v[0] for f, v in locks.items()
                if f.startswith("services/control-plane/app/") and v[0]}
    cp = before["control-plane"][0]
    rows = docker("exec", cp, "sha256sum", *sorted(expected))
    if (len(expected) != 7 or len(rows.splitlines()) != len(expected)
            or rows != "\n".join(f"{expected[f]}  {f}" for f in sorted(expected))):
        raise SystemExit("STOP: running control plane differs from the pre-patch source")
    for path in ("/app/app/wangp.py", "/opt/b1/wangp-web"):
        docker("exec", cp, "test", "!", "-e", path)
    if running_bases() != before:
        raise SystemExit("STOP: services changed during check")
    print("Both running image pins and seven pre-patch modules match. Not restart approval.")


def check(root, patched=False):
    differences = []
    for name, hashes in json.loads((HERE / "paths.json").read_text()).items():
        path = root / name
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            raise SystemExit("Unsafe source: " + name)
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        if actual != hashes[int(patched)]:
            differences.append(name)
    if differences:
        raise SystemExit("STOP: changed or unexpected source, merge manually: " + ", ".join(differences))
    sp.run(["git", "apply", "--check", "--whitespace=error", *(["--reverse"] if patched else []),
            str(HERE / "integration.patch")], cwd=root, check=True, timeout=30)
    print("Reverse" if patched else "Forward", "source check passed. No changes made.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("checkout", type=Path)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--patched", action="store_true", help="check for rollback")
    group.add_argument("--running", action="store_true", help="also check the running unmodified B1 images (read only)")
    args = p.parse_args()
    check(args.checkout.resolve(strict=True), args.patched)
    if args.running:
        check_running()
