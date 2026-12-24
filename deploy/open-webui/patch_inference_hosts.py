"""Patch only the final, access-filtered picker response in the pinned image."""
from pathlib import Path

MAIN = Path("/app/backend/open_webui/main.py")
IMPORT_AFTER = "from open_webui.utils.json_codec import JSONCodec\n"
IMPORT = "from open_webui.b1_inference_hosts import label_inference_hosts\n"
RETURN = "    try:\n        return JSONResponse({'data': models})\n    except (TypeError, ValueError):\n        return {'data': models}\n"
LABEL = "    models = label_inference_hosts(models)\n"


def patch(path: Path = MAIN) -> None:
    source = path.read_text(encoding="utf-8")
    if IMPORT in source and LABEL + RETURN in source:
        return
    if (source.count(IMPORT_AFTER) != 1 or source.count(RETURN) != 1
            or IMPORT in source or LABEL in source
            or RETURN not in source.partition("async def get_models(")[2].partition("@app.get('/api/models/base')")[0]):
        raise RuntimeError("Open WebUI inference-host picker anchor drifted")
    source = source.replace(IMPORT_AFTER, IMPORT_AFTER + IMPORT).replace(RETURN, LABEL + RETURN)
    compile(source, str(path), "exec")
    path.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    patch()
