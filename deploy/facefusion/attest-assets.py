#!/usr/bin/env python3
"""Create a deterministic B1 attestation for a staged FaceFusion asset tree."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path


UPSTREAM_DOCKER_COMMIT = "502497c21b2d1d1e7b5dd8e1f71bdab03fb8d0be"
FACEFUSION_COMMIT = "435521dca8f98dee15fe67abadea6fc4a579f095"
UPSTREAM_IMAGE_DIGEST = "sha256:32e79b5eb3533aa83153b4f498f1e9096608dd6860e0354c0f60682559305f2b"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect(root: Path, output: Path) -> list[dict[str, object]]:
    files: list[dict[str, object]] = []
    for path in sorted(root.rglob("*")):
        if path == output or path.name.endswith(".partial"):
            continue
        if path.is_symlink():
            raise ValueError(f"asset tree contains a symlink: {path.relative_to(root)}")
        if not path.is_file():
            continue
        size = path.stat().st_size
        if size < 1:
            raise ValueError(f"asset is empty: {path.relative_to(root)}")
        files.append(
            {
                "path": path.relative_to(root).as_posix(),
                "size_bytes": size,
                "sha256": sha256(path),
            }
        )
    if not files:
        raise ValueError("asset tree is empty")
    return files


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    root = args.root.resolve(strict=True)
    output = (args.output or root / ".b1-asset-manifest.json").resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    files = collect(root, output)
    payload = {
        "schema": "b1-facefusion-asset-attestation/v1",
        "version": "3.8.3",
        "download_scope": "lite",
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "source": {
            "facefusion_docker_commit": UPSTREAM_DOCKER_COMMIT,
            "facefusion_commit": FACEFUSION_COMMIT,
            "upstream_image_digest": UPSTREAM_IMAGE_DIGEST,
        },
        "file_count": len(files),
        "total_size_bytes": sum(int(entry["size_bytes"]) for entry in files),
        "files": files,
    }
    temporary = output.with_name(output.name + ".partial")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, output)


if __name__ == "__main__":
    main()
