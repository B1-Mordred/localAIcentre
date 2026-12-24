#!/usr/bin/env python3
"""Publish verified LivePortrait additions without mutating old B1 model views."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath


REPOSITORY = "facefusion/models-3.0.0"
REVISION = "728b9659bd9691bf32cbf7f61af478d94b7ba81e"
ASSET_VERSION = "facefusion-3.8.3-liveportrait-v1"
# Exact pairs referenced by face_editor and expression_restorer in 3.8.3.
MODELS = {
    "feature_extractor": (3354251, "980d26afc9af6d1b6c946329df08b89a4a8582c9bb668d9475f5254e69434d15", "b6ca08de"),
    "motion_extractor": (112636642, "ef4a00ff50d5d864994eeecb226dc3b298e62afacec8fa4fc8b912835ec4b0ab", "1278bb27"),
    "generator": (222263347, "db9274114fed504226c5921fc736b9558505e68682e7448631aea7b62cb3048a", "ea09ef95"),
    "eye_retargeter": (581421, "13cf8b06f0a314e6e65b4a47fea5ce270edb79cd54359c4d273f2c139820276b", "ec641c99"),
    "lip_retargeter": (151022, "0f5b76344d0bfbb44c8a0b1ec57a4a7c36fd38db530338777a48c4a33a02d71f", "8dc8828b"),
    "stitcher": (193259, "c6683427edf3e0c3a86e61b1dea1e6dad56c557f5e711fec93966cfb34fd5f87", "c0a89576"),
}


def checksums(path: Path) -> tuple[int, str, str]:
    digest = hashlib.sha256()
    crc = 0
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
            crc = zlib.crc32(chunk, crc)
    return size, digest.hexdigest(), format(crc, "08x")


def verify(path: Path, size: int, sha256: str, crc: str | None = None) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or symlinked asset: {path.name}")
    actual_size, actual_sha, actual_crc = checksums(path)
    if (actual_size, actual_sha) != (size, sha256) or (crc is not None and actual_crc != crc):
        raise ValueError(f"asset verification failed: {path.name}")


def download(path: Path, size: int, sha256: str, crc: str | None = None) -> None:
    if path.exists():
        verify(path, size, sha256, crc)
        return
    partial = path.with_name(path.name + ".partial")
    if partial.is_symlink():
        raise ValueError("staging file must not be a symlink")
    url = f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/{path.name}"
    subprocess.run(
        ["curl", "--fail", "--location", "--silent", "--show-error", "--connect-timeout", "15",
         "--max-time", "600", "--retry", "2", "--output", str(partial), url],
        check=True, timeout=1900,
    )
    verify(partial, size, sha256, crc)
    with partial.open("rb") as handle:
        os.fsync(handle.fileno())
    partial.chmod(0o444)
    os.replace(partial, path)


def checked_inventory(root: Path) -> list[dict]:
    payload = json.loads((root / ".b1-asset-manifest.json").read_text())
    entries = payload["files"]
    if len(entries) != payload["file_count"]:
        raise ValueError("attestation file count mismatch")
    seen: set[str] = set()
    for entry in entries:
        relative = PurePosixPath(entry["path"])
        if relative.is_absolute() or ".." in relative.parts or str(relative) in seen:
            raise ValueError("unsafe or duplicate attestation path")
        seen.add(str(relative))
        path = root / relative
        if any(parent.is_symlink() for parent in path.parents if parent != root.parent):
            raise ValueError("symlinked asset parent")
        verify(path, entry["size_bytes"], entry["sha256"])
        if path.stat().st_mode & 0o222:
            raise ValueError("prior published asset is writable")
    if sum(entry["size_bytes"] for entry in entries) != payload["total_size_bytes"]:
        raise ValueError("attestation byte count mismatch")
    return entries


def provision(previous: Path, destination: Path) -> dict:
    previous = previous.resolve(strict=True)
    destination = destination.absolute()
    if destination.name != ASSET_VERSION or destination.parent.resolve() != previous.parent:
        raise ValueError("destination must be the pinned sibling version")
    if destination.exists() or destination.is_symlink():
        checked_inventory(destination / ".assets")
        for name, (size, sha, crc) in MODELS.items():
            verify(destination / ".assets/models" / f"live_portrait_{name}.onnx", size, sha, crc)
            expected = crc.encode("ascii")
            verify(destination / ".assets/models" / f"live_portrait_{name}.hash", 8, hashlib.sha256(expected).hexdigest())
        print("Existing published version verified; nothing changed.")
        return json.loads((destination / ".assets/.b1-asset-manifest.json").read_text())
    old_assets = previous / ".assets"
    inventory = checked_inventory(old_assets)
    staging = destination.with_name(destination.name + ".partial")
    if staging.is_symlink():
        raise ValueError("staging directory must not be a symlink")
    model_dir = staging / ".assets/models"
    model_dir.mkdir(parents=True, exist_ok=True)
    for entry in inventory:
        source = old_assets / entry["path"]
        target = staging / ".assets" / entry["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            verify(target, entry["size_bytes"], entry["sha256"])
        else:
            os.link(source, target)
    def download_pair(item: tuple[str, tuple[int, str, str]]) -> None:
        name, (size, sha, crc) = item
        base = model_dir / f"live_portrait_{name}"
        download(base.with_suffix(".hash"), 8, hashlib.sha256(crc.encode("ascii")).hexdigest())
        download(base.with_suffix(".onnx"), size, sha, crc)
        print(f"Verified live_portrait_{name}: {size} bytes, SHA-256 and CRC32", flush=True)
    with ThreadPoolExecutor(max_workers=3) as executor:
        list(executor.map(download_pair, MODELS.items()))
    spec = importlib.util.spec_from_file_location("asset_attestation", Path(__file__).with_name("attest-assets.py"))
    assert spec and spec.loader
    attest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(attest)
    output = staging / ".assets/.b1-asset-manifest.json"
    files = attest.collect(staging / ".assets", output)
    payload = {
        "schema": "b1-facefusion-asset-attestation/v1", "version": "3.8.3",
        "asset_version": ASSET_VERSION, "download_scope": "lite-standard+liveportrait",
        "generated_at": datetime.now(UTC).isoformat(),
        "source": {"facefusion_docker_commit": attest.UPSTREAM_DOCKER_COMMIT,
                   "facefusion_commit": attest.FACEFUSION_COMMIT,
                   "upstream_image_digest": attest.UPSTREAM_IMAGE_DIGEST},
        "additions": {"repository": REPOSITORY, "revision": REVISION,
                      "license": "MIT (KwaiVGI LivePortrait, pinned FaceFusion model metadata)",
                      "upstream_release": "models-3.0.0"},
        "file_count": len(files), "total_size_bytes": sum(e["size_bytes"] for e in files), "files": files,
    }
    partial = output.with_name(output.name + ".partial")
    with partial.open("w") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, output)
    for path in (staging, *staging.rglob("*")):
        if path.is_symlink():
            raise ValueError("staging tree must not contain symlinks")
        if path.is_dir():
            path.chmod(0o555)
        elif path.stat().st_mode & 0o222:
            path.chmod(0o444)
    os.rename(staging, destination)
    directory_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    print(f"Published {destination.name}: {len(files)} files, {payload['total_size_bytes']} bytes")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous_version", type=Path)
    parser.add_argument("new_version", type=Path)
    args = parser.parse_args()
    provision(args.previous_version, args.new_version)


if __name__ == "__main__":
    main()
