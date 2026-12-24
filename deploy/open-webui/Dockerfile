FROM ghcr.io/open-webui/open-webui:v0.14.3@sha256:49abb55aed2a250949a39c37078a997b8ab3df6a4dee1affc3e52f706349d076

COPY b1-open-webui-entrypoint.sh /usr/local/bin/b1-open-webui-entrypoint.sh
COPY b1_cancel_bridge.py /app/backend/open_webui/b1_cancel_bridge.py
COPY patch_tasks.py /tmp/b1-patch-open-webui-tasks.py
COPY patch_managed_web_defaults.py /tmp/b1-patch-open-webui-managed-web-defaults.py
COPY patch_reasoning_tool_loops.py /tmp/b1-patch-open-webui-reasoning-tool-loops.py
COPY b1_web_evidence.py /app/backend/open_webui/b1_web_evidence.py
COPY patch_web_evidence.py /tmp/b1-patch-open-webui-web-evidence.py
COPY b1_web_fetch.py /app/backend/open_webui/b1_web_fetch.py
COPY patch_managed_fetch.py /tmp/b1-patch-open-webui-managed-fetch.py
COPY b1_context_budget.py /app/backend/open_webui/b1_context_budget.py
COPY --from=b1_context_common /context_compaction.py /app/backend/open_webui/b1_context_compaction.py
COPY patch_context_budget.py /tmp/b1-patch-open-webui-context-budget.py
COPY b1_inference_hosts.py /app/backend/open_webui/b1_inference_hosts.py
COPY patch_inference_hosts.py /tmp/b1-patch-open-webui-inference-hosts.py
RUN chmod 0555 /usr/local/bin/b1-open-webui-entrypoint.sh \
    && python /tmp/b1-patch-open-webui-tasks.py \
    && python /tmp/b1-patch-open-webui-managed-web-defaults.py \
    && python /tmp/b1-patch-open-webui-reasoning-tool-loops.py \
    && python /tmp/b1-patch-open-webui-web-evidence.py \
    && python /tmp/b1-patch-open-webui-managed-fetch.py \
    && python /tmp/b1-patch-open-webui-context-budget.py \
    && python /tmp/b1-patch-open-webui-inference-hosts.py \
    && rm /tmp/b1-patch-open-webui-inference-hosts.py \
    && rm /tmp/b1-patch-open-webui-context-budget.py \
    && rm /tmp/b1-patch-open-webui-managed-fetch.py \
    && rm /tmp/b1-patch-open-webui-tasks.py /tmp/b1-patch-open-webui-managed-web-defaults.py /tmp/b1-patch-open-webui-reasoning-tool-loops.py /tmp/b1-patch-open-webui-web-evidence.py \
    && chgrp -R 999 /app/backend/open_webui/static \
    && chmod -R g+rwX /app/backend/open_webui/static

ENTRYPOINT ["/usr/local/bin/b1-open-webui-entrypoint.sh"]
CMD ["bash", "start.sh"]
