"""Stage a minimal, reproducible worker build. No Hub credentials, model downloads or deployments."""
from argparse import ArgumentParser
import hashlib
from pathlib import Path
import shutil
import subprocess as sp
import tempfile

BASE = Path(__file__).resolve().parent
ENGINE = "57dacc42903f0e7e7bff46c771edf6f232d5a801"
ARCHIVE = "ef089c84d6efbe0e5b024388e82bed0c1b1b5e9a7bd0225ff6e8186144ad3cbb"
TOKENIZER = "254186a966a3df7e48f1a4705f4b9fc35b481c25"


def require_hash(file, digest):
    if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
        raise RuntimeError(f"Unexpected digest for {file.name}")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("context", type=Path, help="new empty directory to create")
    parser.add_argument("--wan-source", type=Path, help="pinned Git repository, otherwise fetch exact commit")
    parser.add_argument("--tokenizer", type=Path, help="three local tokenizer JSONs, otherwise fetch pinned files")
    parser.add_argument("--layer-only", action="store_true", help="use pinned local dependency image; never fetch")
    args = parser.parse_args()
    target = args.context
    target.mkdir(mode=0o700, exist_ok=False)
    for file in ("Dockerfile.layer", "constraints-cu126.txt", "render.py", "worker.py"):
        shutil.copyfile(BASE / file, target / file)
    if args.layer_only:
        print("Offline build context:", target)
        return
    for file in ("Dockerfile", "requirements.in", "tokenizer.sha256"):
        shutil.copyfile(BASE / file, target / file)
    shutil.copyfile(BASE.parent / "comfyui/video-weights.json", target / "video-weights.json")
    with tempfile.TemporaryDirectory(prefix="b1-wangp-src-") as temp:
        repo = args.wan_source or Path(temp)
        git = ["git", "-C", str(repo)]
        if not args.wan_source:
            sp.run(git + ["init", "-q"], check=True, timeout=15)
            sp.run(git + ["fetch", "--no-tags", "--depth=1", "https://github.com/deepbeepmeep/WanGP.git",
                          ENGINE], check=True, timeout=600)
        archive = target.resolve() / "WanGP.tar.gz"
        sp.run(git + ["archive", "--format=tar.gz", "--output", str(archive), ENGINE], check=True, timeout=120)
        require_hash(archive, ARCHIVE)
    (target / "tokenizer").mkdir()
    for line in (BASE / "tokenizer.sha256").read_text().splitlines():
        expected, relative = line.split()
        file = target / relative
        if file.parent != target / "tokenizer" or file.suffix != ".json":
            raise ValueError("Invalid tokenizer lock")
        if args.tokenizer:
            shutil.copyfile(args.tokenizer / file.name, file)
        else:
            url = f"https://huggingface.co/DeepBeepMeep/Wan2.1/resolve/{TOKENIZER}/umt5-xxl/{file.name}"
            sp.run(["curl", "-q", "--proto", "=https", "--proto-redir", "=https", "-fsSL",
                    "--max-time", "180", "--max-filesize", "64000000", "--output", str(file), url],
                   check=True, timeout=190)
        require_hash(file, expected)
    print("Source and tokenizer verified:", target)


if __name__ == "__main__":
    main()
