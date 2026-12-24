from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "deploy" / "open-webui"


def wrapper_module(name):
    spec = importlib.util.spec_from_file_location(name, WRAPPER / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


label_inference_hosts = wrapper_module("b1_inference_hosts").label_inference_hosts
patcher = wrapper_module("patch_inference_hosts")


class OpenWebUIInferenceHostTests(unittest.TestCase):
    def test_only_display_name_changes_even_on_cached_or_repeated_results(self):
        for host in ("B1", "P40"):
            with self.subTest(host=host):
                original = {
                    "id": "chat-quality", "name": "GPT-OSS · Quality",
                    "status": "installed", "b1_inference_host": host,
                    "info": {"name": "GPT-OSS · Quality", "meta": {"tags": ["test"]}},
                }
                labeled = label_inference_hosts([original])
                self.assertEqual(labeled, [{**original, "name": f"[{host}] GPT-OSS · Quality"}])
                self.assertEqual(original["name"], "GPT-OSS · Quality")
                self.assertEqual(label_inference_hosts(labeled), labeled)
                updated = label_inference_hosts([{**labeled[0], "b1_inference_host": "B1"}])
                self.assertEqual(updated[0]["name"], "[B1] GPT-OSS · Quality")

    def test_unavailable_unknown_and_other_providers_are_not_promised_a_worker(self):
        models = [
            {"id": "chat-coding", "status": "uninstalled", "b1_inference_host": "B1"},
            {"id": "vision-default", "status": "uninstalled"},
            {"id": "other", "status": "installed", "b1_inference_host": "elsewhere"},
            {"id": "not-b1", "name": "External", "preferred_runtime": "localai"},
            {"id": "custom", "preset": True, "info": {"base_model_id": "not-visible"}},
        ]
        self.assertEqual(label_inference_hosts(models), models)

    def test_visible_preset_inherits_label_without_renaming_its_base(self):
        models = [
            {"id": "custom", "preset": True, "name": "My own", "info": {"base_model_id": "laguna-s-long"}},
            {"id": "laguna-s-long", "status": "installed", "b1_inference_host": "P40"},
        ]
        self.assertEqual([x["name"] for x in label_inference_hosts(models)], ["[P40] My own", "[P40] laguna-s-long"])
        self.assertNotIn("name", models[1])

    def test_patch_is_idempotent_and_rejects_an_ambiguous_endpoint(self):
        fixture = (
            patcher.IMPORT_AFTER + "async def get_models():\n"
            "    models = await get_filtered_models([], user)\n" + patcher.RETURN
            + "@app.get('/api/models/base')\nasync def get_base_models():\n    return {'data': models}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "main.py"
            path.write_text(fixture)
            patcher.patch(path)
            patcher.patch(path)
            patched = path.read_text()
            self.assertEqual(patched.count(patcher.LABEL), 1)
            self.assertLess(patched.index("get_filtered_models"), patched.index(patcher.LABEL))
            for invalid in (fixture.replace("get_models()", "another_endpoint()"), fixture + fixture):
                path.write_text(invalid)
                with self.assertRaises(RuntimeError):
                    patcher.patch(path)
                self.assertEqual(path.read_text(), invalid)
