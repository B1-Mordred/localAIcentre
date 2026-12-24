"""Decorate Open WebUI's picker response, not persisted names or model IDs."""
import re

_PREFIX = re.compile(r"^(?:\[(?:B1|P40)\]\s*)+")


def label_inference_hosts(models: list[dict]) -> list[dict]:
    # Overrides replace the upstream name. Apply labels after that merge, and
    # never edit a dict shared with the inference router or the model cache.
    by_id = {model["id"]: model for model in models}
    result = []
    for model in models:
        source = model
        if model.get("preset"):
            base_id = (model.get("info") or {}).get("base_model_id")
            source = by_id.get(base_id, {})
        host = source.get("b1_inference_host")
        if host in ("B1", "P40") and source.get("status") == "installed":
            name = model.get("name") or model["id"]
            model = {**model, "name": f"[{host}] {_PREFIX.sub('', name)}"}
        result.append(model)
    return result
