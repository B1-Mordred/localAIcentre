# Runtime base and pure Python HTTP stack come from the already deployed local images.
FROM b1-ai-hub/strata:compact-32k-20261224@sha256:2eda1044b4c246c23261119d86ab53eda5c97729a341c5826bf1b187eaf78d08 AS http
FROM b1-ai-hub/voicebox:maint-20261224@sha256:16763e99eeea4ac3f623bb53162899f7c4abb7bdddcdce554253a1217a3adc3b AS omp
FROM python:3.12-slim@sha256:401f6e1a67dad31a1bd78e9ad22d0ee0a3b52154e6bd30e90be696bb6a3d7461
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=omp /usr/lib/x86_64-linux-gnu/libgomp.so.1.0.0 /usr/lib/x86_64-linux-gnu/libgomp.so.1
COPY --from=http /usr/local/lib/python3.12/site-packages/ /usr/local/lib/python3.12/site-packages/
COPY --from=b1_context_common context_budget.py .
COPY bienenelfe.manifest.json bridge.py ./
USER 999:999
CMD ["python", "-m", "uvicorn", "bridge:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-graceful-shutdown", "12"]
