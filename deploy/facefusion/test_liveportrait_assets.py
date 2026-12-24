from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("liveportrait_assets", Path(__file__).with_name("provision-liveportrait.py"))
assert SPEC and SPEC.loader
assets = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(assets)


class LivePortraitAssetsTests(unittest.TestCase):
    def test_exact_pinned_dependencies(self):
        self.assertEqual(set(assets.MODELS), {"feature_extractor", "motion_extractor", "generator", "eye_retargeter", "lip_retargeter", "stitcher"})
        self.assertEqual(assets.REVISION, "728b9659bd9691bf32cbf7f61af478d94b7ba81e")
        self.assertEqual(sum(model[0] for model in assets.MODELS.values()), 339179942)

    def test_bytes_sha_crc_and_symlinks_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.onnx"
            data = b"neutral test artifact"
            path.write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            crc = format(zlib.crc32(data), "08x")
            assets.verify(path, len(data), sha, crc)
            for size, digest, expected_crc in ((1, sha, crc), (len(data), "0" * 64, crc), (len(data), sha, "00000000")):
                with self.assertRaisesRegex(ValueError, "verification failed"):
                    assets.verify(path, size, digest, expected_crc)
            link = Path(directory) / "symlink.onnx"
            link.symlink_to(path)
            with self.assertRaisesRegex(ValueError, "symlinked"):
                assets.verify(link, len(data), sha, crc)

    def test_download_publishes_only_verified_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "live_portrait_generator.onnx"
            data = b"verified artifact"
            def fetch(command, **kwargs):
                Path(command[command.index("--output") + 1]).write_bytes(data)
                self.assertIn(assets.REVISION, command[-1])
                self.assertIn("--max-time", command)
            with patch.object(assets.subprocess, "run", side_effect=fetch):
                assets.download(path, len(data), hashlib.sha256(data).hexdigest())
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(path.stat().st_mode & 0o222, 0)
            self.assertFalse(path.with_name(path.name + ".partial").exists())
            with patch.object(assets.subprocess, "run") as fetch_again:
                assets.download(path, len(data), hashlib.sha256(data).hexdigest())
                fetch_again.assert_not_called()

    def test_corrupt_download_never_published(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.onnx"
            def fetch(command, **kwargs):
                Path(command[command.index("--output") + 1]).write_bytes(b"corrupt")
            with patch.object(assets.subprocess, "run", side_effect=fetch), self.assertRaises(ValueError):
                assets.download(path, 1, "0" * 64)
            self.assertFalse(path.exists())

    def test_inventory_rejects_escape_duplicates_writable_and_corrupt_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "model.onnx"
            model.write_bytes(b"x")
            entry = {"path": "model.onnx", "size_bytes": 1, "sha256": hashlib.sha256(b"x").hexdigest()}
            def save(entries, total=1):
                (root / ".b1-asset-manifest.json").write_text(json.dumps({"files": entries, "file_count": len(entries), "total_size_bytes": total}))
            save([entry])
            with self.assertRaisesRegex(ValueError, "writable"):
                assets.checked_inventory(root)
            model.chmod(0o444)
            assets.checked_inventory(root)
            for entries in ([{**entry, "path": "../model.onnx"}], [entry, entry], [{**entry, "sha256": "0" * 64}]):
                save(entries)
                with self.assertRaises(ValueError):
                    assets.checked_inventory(root)

    def test_compose_preserves_readonly_versioned_mount(self):
        source = Path(__file__).resolve().parents[1] / "remote-p40-worker/compose.yaml"
        text = source.read_text()
        self.assertIn("${B1_P40_FACEFUSION_ASSET_VERSION:-facefusion-3.8.3-liveportrait-v1}/.assets:/facefusion/.assets:ro", text)

    def test_publication_preserves_baseline_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = Path(directory) / "previous"
            root = previous / ".assets"
            (root / "models").mkdir(parents=True)
            original = root / "models/baseline.onnx"
            original.write_bytes(b"baseline")
            original.chmod(0o400)
            entry = {"path": "models/baseline.onnx", "size_bytes": 8, "sha256": hashlib.sha256(b"baseline").hexdigest()}
            old_attestation = root / ".b1-asset-manifest.json"
            old_attestation.write_text(json.dumps({"files": [entry], "file_count": 1, "total_size_bytes": 8}))
            old_content = old_attestation.read_bytes()
            data = b"neutral model"
            crc = format(zlib.crc32(data), "08x")
            models = {"generator": (len(data), hashlib.sha256(data).hexdigest(), crc)}
            def fetch(command, **kwargs):
                path = Path(command[command.index("--output") + 1])
                path.write_bytes(crc.encode() if ".hash" in path.name else data)
            target = Path(directory) / assets.ASSET_VERSION
            with patch.dict(assets.MODELS, models, clear=True), patch.object(assets.subprocess, "run", side_effect=fetch):
                result = assets.provision(previous, target)
                self.assertEqual(result["file_count"], 3)
                self.assertEqual(assets.provision(previous, target)["file_count"], 3)
            self.assertEqual(original.read_bytes(), b"baseline")
            self.assertEqual(original.stat().st_mode & 0o777, 0o400)
            self.assertEqual(old_attestation.read_bytes(), old_content)
            self.assertEqual((target / ".assets/models/baseline.onnx").stat().st_ino, original.stat().st_ino)
            self.assertEqual(target.stat().st_mode & 0o222, 0)
            self.assertFalse(target.with_name(target.name + ".partial").exists())

    def test_catalog_contains_every_pinned_pair(self):
        catalog = Path(__file__).resolve().parents[2] / "model-catalog/seed/facefusion-3.8.3-assets.manifest.json"
        payload = json.loads(catalog.read_text())
        files = {item["path"]: item for item in payload["files"]}
        self.assertEqual(len(files), 88)
        self.assertEqual(sum(item["size_bytes"] for item in files.values()), 8674329070)
        for name, (size, sha, crc) in assets.MODELS.items():
            self.assertEqual(files[f"models/live_portrait_{name}.onnx"]["sha256"], sha)
            self.assertEqual(files[f"models/live_portrait_{name}.onnx"]["size_bytes"], size)
            self.assertEqual(files[f"models/live_portrait_{name}.hash"]["sha256"], hashlib.sha256(crc.encode()).hexdigest())

    def test_catalog_is_accepted_by_actual_b1_parser(self):
        source = Path(__file__).resolve().parents[2]
        sys.path.insert(0, str(source / "services/control-plane"))
        from app.catalog import parse_manifest_payload
        payload = json.loads((source / "model-catalog/seed/facefusion-3.8.3-assets.manifest.json").read_text())
        manifest = parse_manifest_payload(payload)
        self.assertEqual(len(manifest.files), 88)


if __name__ == "__main__":
    unittest.main()
