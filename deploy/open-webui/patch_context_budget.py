"""Fail-closed, idempotent patch of the pinned provider call boundary."""
from pathlib import Path

PATH = Path('/app/backend/open_webui/routers/openai.py')
COMPACTION = Path('/app/backend/open_webui/utils/context_compaction.py')
IMPORT = 'from open_webui.b1_context_budget import prepare_b1_context\n'
OLD = "    payload = JSONCodec.dumps(payload)\n"
NEW = ("    payload = await prepare_b1_context(request, payload, user, model, request_url, headers, cookies)\n" + OLD)
CODEC = 'from open_webui.utils.json_codec import JSONCodec\n'
CHECKPOINT = '    messages, summary = _apply_latest_summary_checkpoint(messages)\n    system_prompt = system_prompt or '
DEFER = ('    messages, summary = _apply_latest_summary_checkpoint(messages)\n'
         '    # B1 measures the complete provider payload, including tools and retrieval.\n'
         "    if uses_provider_context_budget(metadata.get('model')):\n"
         "        return MessageSplit(system_messages, summary, [], messages)\n"
         '    system_prompt = system_prompt or ')


def patch(path=PATH):
    source = path.read_text()
    if NEW in source and IMPORT in source:
        return
    if source.count(OLD) != 1 or source.count(CODEC) != 1 or 'async def generate_chat_completion(' not in source:
        raise RuntimeError('Open WebUI provider context-budget anchor drifted')
    source = source.replace(CODEC, CODEC + IMPORT, 1).replace(OLD, NEW)
    compile(source, str(path), 'exec')
    path.write_text(source)


def patch_compaction(path=COMPACTION):
    source = path.read_text()
    if DEFER in source:
        return
    # Only automatic splits, never the explicit manual compactor.
    if source.count(CHECKPOINT) != 1 or source.count(CODEC) != 1:
        raise RuntimeError('Open WebUI initial compactor anchor drifted')
    source = source.replace(CODEC,
        CODEC + 'from open_webui.b1_context_budget import uses_provider_context_budget\n', 1)
    source = source.replace(CHECKPOINT, DEFER, 1)
    compile(source, str(path), 'exec')
    path.write_text(source)


if __name__ == '__main__':
    patch()
    patch_compaction()
