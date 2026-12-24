from __future__ import annotations

import copy
import logging
import os
import re

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from . import migrate


FACEFUSION_FILE_PATH_PATTERN = re.compile(r"(/(?:facefusion/ui/)?gradio_api/file(?:=|%3[dD]))[^?\s\"]+")


def redact_sensitive_request_path(value: str) -> str:
    return FACEFUSION_FILE_PATH_PATTERN.sub(r"\1REDACTED", value)


class SensitiveRequestPathFilter(logging.Filter):
    """Keep private Gradio upload basenames out of Uvicorn logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_request_path(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact_sensitive_request_path(value) if isinstance(value, str) else value for value in record.args)
        elif isinstance(record.args, dict):
            record.args = {
                key: redact_sensitive_request_path(value) if isinstance(value, str) else value
                for key, value in record.args.items()
            }
        return True


def uvicorn_log_config() -> dict:
    config = copy.deepcopy(LOGGING_CONFIG)
    config.setdefault("filters", {})["b1_sensitive_request_paths"] = {"()": SensitiveRequestPathFilter}
    for handler in config.get("handlers", {}).values():
        handler.setdefault("filters", []).append("b1_sensitive_request_paths")
    return config


def bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def main() -> None:
    if bool_env("B1_DB_MIGRATIONS_ENABLED", True):
        migrate.upgrade("head")
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, log_config=uvicorn_log_config())


if __name__ == "__main__":
    main()
