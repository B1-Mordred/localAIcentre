FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    B1_MODEL_CACHE=/cache

WORKDIR /app

COPY b1_model_client /app/b1_model_client

RUN groupadd --system --gid 10001 b1 \
    && useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin b1 \
    && mkdir -p /cache \
    && chown -R 10001:10001 /cache

USER 10001:10001
VOLUME ["/cache"]

ENTRYPOINT ["python", "-m", "b1_model_client"]
CMD ["daemon", "--cache", "/cache"]
