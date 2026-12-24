"""Create allowlisted build contexts. Never import B1 configuration or copy credentials."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil

from check import HERE, check


def stage(root, web, out):
    check(root, patched=True)
    out.mkdir(mode=0o700, exist_ok=False)
    cp = out / "control"
    frontend = out / "studio"
    (cp / "app").mkdir(parents=True)
    frontend.mkdir()
    for name in json.loads((HERE / "paths.json").read_text()):
        if name.startswith("services/control-plane/app/"):
            shutil.copyfile(root / name, cp / "app" / Path(name).name)
    ui = cp / "wangp-web"
    assets = (HERE.parent / "web/gradio-5.29.assets").read_text().splitlines()
    for name in ["index.html", "config.js", "studio.js", "theme.css", "LICENSE.txt", "assets/studio.css",
                 *["assets/" + asset for asset in assets]]:
        source = web / name
        if not source.resolve(strict=True).is_relative_to(web) or not source.is_file():
            raise SystemExit("Unsafe UI path: " + name)
        dest = ui / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    for name in ("studio.js", "studio.css"):
        if (HERE.parent / "web" / name).read_bytes() != (ui / ("assets/" if name.endswith(".css") else "") / name).read_bytes():
            raise SystemExit("Stale UI; rebuild it: " + name)
    dist = root / "web/media-studio/dist"
    index = (dist / "index.html").read_text()
    chunks = re.findall(r'(?:href|src)="[./]*(assets/[\w.-]+\.(?:js|css))"', index)
    if not chunks or not any("lan-p40-wangp" in (dist / chunk).read_text() for chunk in chunks if chunk.endswith(".js")):
        raise SystemExit("Missing or stale Studio build")
    for name in ["index.html", *chunks]:
        source = dist / name
        if not source.resolve(strict=True).is_relative_to(dist):
            raise SystemExit("Unsafe Studio path: " + name)
        dest = frontend / "dist" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    for recipe, folder in (("Dockerfile.control-plane", cp), ("Dockerfile.studio", frontend)):
        shutil.copyfile(HERE / recipe, folder / "Dockerfile")
    paths = sorted(f for f in out.rglob("*") if f.is_file())
    for directory in (f for f in out.rglob("*") if f.is_dir()):
        directory.chmod(0o755)
    with (out / "SHA256SUMS").open("x") as stream:
        for path in paths:
            path.chmod(0o644)
            print(hashlib.sha256(path.read_bytes()).hexdigest(), " " + path.relative_to(out).as_posix(), file=stream)
    print("Staged", len(paths), "files;", sum(f.stat().st_size for f in paths), "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("web", type=Path)
    parser.add_argument("out", type=Path)
    opt = parser.parse_args()
    stage(opt.checkout.resolve(), opt.web.resolve(), opt.out.resolve())
