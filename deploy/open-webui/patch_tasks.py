from __future__ import annotations

from pathlib import Path


TASKS_PATH = Path("/app/backend/open_webui/runs.py")
IMPORT_ANCHOR = "from open_webui.env import REDIS_KEY_PREFIX, REDIS_RESPONSE_STREAM_TTL, REDIS_TASK_TTL\n"
IMPORT_LINE = "from open_webui.b1_cancel_bridge import cancel_b1_chat_stream\n"
FUNCTION_ANCHOR = '''async def stop_item_runs(redis: Redis, item_id: str):
    """
    Stop all runs associated with a specific item ID.
    """
'''
FUNCTION_REPLACEMENT = FUNCTION_ANCHOR + "    await cancel_b1_chat_stream(item_id)\n"


def patch_tasks(path: Path = TASKS_PATH) -> None:
    source = path.read_text(encoding="utf-8")
    if IMPORT_LINE not in source:
        if source.count(IMPORT_ANCHOR) != 1:
            raise RuntimeError("Open WebUI tasks import anchor not found")
        source = source.replace(IMPORT_ANCHOR, IMPORT_ANCHOR + IMPORT_LINE, 1)
    if "    await cancel_b1_chat_stream(item_id)\n" not in source:
        if source.count(FUNCTION_ANCHOR) != 1:
            raise RuntimeError("Open WebUI stop_item_runs anchor not found")
        source = source.replace(FUNCTION_ANCHOR, FUNCTION_REPLACEMENT, 1)
    if source.count(FUNCTION_REPLACEMENT) != 1 or source.count(IMPORT_LINE) != 1:
        raise RuntimeError("Open WebUI cancellation bridge is ambiguous")
    compile(source, str(path), "exec")
    path.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    patch_tasks()
