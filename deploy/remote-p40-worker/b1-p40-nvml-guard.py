#!/usr/bin/env python3
"""Recover B1 P40 containers that lose NVIDIA access after daemon-reload."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence


MANAGED_SERVICES = (
    "deepseek-router",
    "laguna-router",
    "localai-worker",
    "pinokio-worker",
    "media-comfyui",
    "media-lipsync",
    "media-manager",
)
ALWAYS_ON_ROUTERS = ("deepseek-router", "laguna-router")
LLM_METRICS_PORTS = {
    "deepseek-router": 8080,
    "laguna-router": 8080,
    "localai-worker": 8080,
}
MEDIA_MANAGER_PORT = 8090
PINOKIO_MANAGER_PORT = 8090
DEFAULT_PROJECT = "b1-p40-worker"
DEFAULT_COMPOSE_FILE = Path("/opt/b1-p40-worker/compose.yaml")
DEFAULT_ENV_FILE = Path("/opt/b1-p40-worker/.env")
DEFAULT_LOCK_FILE = Path("/run/lock/b1-p40-nvml-guard.lock")
PROBE_TIMEOUT_SECONDS = 12
RECOVERY_TIMEOUT_SECONDS = 180


class GuardError(RuntimeError):
    pass


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[[Sequence[str], int], CommandResult]


def run_command(command: Sequence[str], timeout: int) -> CommandResult:
    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CommandResult(124, "", exc.__class__.__name__)
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


def emit(event: str, **fields: Any) -> None:
    print(json.dumps({"event": event, **fields}, sort_keys=True, separators=(",", ":")), flush=True)


def host_nvml_healthy(runner: Runner) -> bool:
    result = runner(
        ("nvidia-smi", "--query-gpu=uuid,power.limit", "--format=csv,noheader,nounits"),
        PROBE_TIMEOUT_SECONDS,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def service_container(project: str, service: str, runner: Runner) -> str | None:
    result = runner(
        (
            "docker",
            "ps",
            "-aq",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ),
        PROBE_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise GuardError(f"docker lookup failed for {service}")
    identifiers = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not identifiers:
        return None
    if len(identifiers) != 1:
        raise GuardError(f"expected one container for {service}, found {len(identifiers)}")
    return identifiers[0]


def container_nvml_healthy(container: str, runner: Runner) -> bool:
    result = runner(("docker", "exec", container, "nvidia-smi", "-L"), PROBE_TIMEOUT_SECONDS)
    return result.returncode == 0 and "GPU " in result.stdout


def container_state(container: str, runner: Runner) -> str | None:
    result = runner(
        ("docker", "inspect", "--format", "{{.State.Status}}", container),
        PROBE_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        return None
    state = result.stdout.strip().lower()
    return state or None


METRICS_SNIPPET = r"""
import json, os, urllib.request
token_path = os.environ.get('B1_RUNTIME_CONTROL_TOKEN_FILE', '/run/secrets/runtime_control_token')
token = open(token_path, encoding='utf-8').read().strip()
request = urllib.request.Request(
    'http://127.0.0.1:{port}{path}',
    headers={{'Authorization': 'Bearer ' + token}},
)
with urllib.request.urlopen(request, timeout=5) as response:
    body = json.loads(response.read(1048576).decode())
print(json.dumps(body, separators=(',', ':')))
""".strip()


def authenticated_metrics(container: str, port: int, path: str, runner: Runner) -> dict[str, Any] | None:
    code = METRICS_SNIPPET.format(port=port, path=path)
    result = runner(("docker", "exec", container, "python3", "-c", code), PROBE_TIMEOUT_SECONDS)
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def request_counts(payload: dict[str, Any] | None) -> tuple[int, int]:
    if not isinstance(payload, dict):
        return -1, -1
    sections = [payload.get("work"), payload.get("laguna")]
    active = 0
    queued = 0
    found = False
    for section in sections:
        if not isinstance(section, dict):
            continue
        found = True
        try:
            active = max(active, int(section.get("active_requests") or 0))
            queued = max(queued, int(section.get("queued_requests") or 0))
        except (TypeError, ValueError):
            return -1, -1
    return (active, queued) if found else (-1, -1)


def process_ids_in_container(container: str, runner: Runner) -> set[str] | None:
    top = runner(("docker", "top", container, "-eo", "pid"), PROBE_TIMEOUT_SECONDS)
    if top.returncode != 0:
        return None
    return {line.strip() for line in top.stdout.splitlines()[1:] if line.strip().isdigit()}


def host_gpu_process_ids(runner: Runner) -> set[str] | None:
    gpu = runner(
        ("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits"),
        PROBE_TIMEOUT_SECONDS,
    )
    if gpu.returncode != 0:
        return None
    return {line.strip() for line in gpu.stdout.splitlines() if line.strip().isdigit()}


def recovery_partition(
    stale: Sequence[str], containers: dict[str, str], runner: Runner
) -> tuple[list[str], dict[str, str]]:
    blocked: dict[str, str] = {}
    gpu_pids = host_gpu_process_ids(runner)
    if gpu_pids is None:
        return [], {service: "host_gpu_process_state_unavailable" for service in stale}

    for service in stale:
        pids = process_ids_in_container(containers[service], runner)
        if pids is None:
            blocked[service] = f"{service}_process_state_unavailable"
        elif pids & gpu_pids:
            blocked[service] = f"{service}_gpu_process_active"

    for service, port in LLM_METRICS_PORTS.items():
        if service not in stale or service in blocked:
            continue
        container = containers.get(service)
        if not container:
            continue
        payload = authenticated_metrics(container, port, "/b1/runtime/metrics", runner)
        active, queued = request_counts(payload)
        if active < 0 or queued < 0:
            blocked[service] = f"{service}_metrics_unavailable"
        elif active or queued:
            blocked[service] = f"{service}_requests_active"

    media_container = containers.get("media-manager")
    media_services = {"media-manager", "media-comfyui", "media-lipsync"} & set(stale)
    if media_container and media_services:
        payload = authenticated_metrics(media_container, MEDIA_MANAGER_PORT, "/b1/runtime/status", runner)
        supervisor = payload.get("comfyui_supervisor") if isinstance(payload, dict) else None
        state = str((supervisor or {}).get("state") or "unknown").lower()
        if state != "suspended":
            for service in media_services:
                blocked[service] = f"media_comfyui_{state}"

    if "pinokio-worker" in stale and "pinokio-worker" not in blocked:
        container = containers.get("pinokio-worker")
        payload = (
            authenticated_metrics(container, PINOKIO_MANAGER_PORT, "/b1/runtime/status", runner)
            if container
            else None
        )
        state = str((payload or {}).get("state") or "unknown").lower()
        if state != "suspended":
            blocked["pinokio-worker"] = f"pinokio_{state}"

    return [service for service in stale if service not in blocked], blocked


def compose_command(compose_file: Path, env_file: Path, project: str, services: Sequence[str]) -> tuple[str, ...]:
    command: list[str] = ["docker", "compose"]
    if env_file.is_file():
        command.extend(("--env-file", str(env_file)))
    command.extend(("-f", str(compose_file), "-p", project, "up", "-d", "--force-recreate", "--no-deps"))
    command.extend(services)
    return tuple(command)


def compose_start_command(
    compose_file: Path, env_file: Path, project: str, services: Sequence[str],
) -> tuple[str, ...]:
    command: list[str] = ["docker", "compose"]
    if env_file.is_file():
        command.extend(("--env-file", str(env_file)))
    command.extend(("-f", str(compose_file), "-p", project, "start"))
    command.extend(services)
    return tuple(command)


def start_created_routers(
    services: Sequence[str], *, compose_file: Path, env_file: Path,
    project: str, runner: Runner,
) -> None:
    unknown = sorted(set(services) - set(ALWAYS_ON_ROUTERS))
    if unknown:
        raise GuardError(f"refusing non-router start: {','.join(unknown)}")
    result = runner(
        compose_start_command(compose_file, env_file, project, services),
        RECOVERY_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise GuardError("compose router start failed")


def recover_services(
    services: Sequence[str],
    *,
    compose_file: Path,
    env_file: Path,
    project: str,
    runner: Runner,
) -> None:
    unknown = sorted(set(services) - set(MANAGED_SERVICES))
    if unknown:
        raise GuardError(f"refusing non-allowlisted services: {','.join(unknown)}")
    # Recreate one service per Compose invocation. A single multi-service
    # command can re-activate depends_on health ordering between two explicitly
    # selected services even with --no-deps. During NVML recovery that can
    # deadlock on a stale dependency which the same command has not repaired
    # yet (for example laguna-router waiting for localai-worker).
    for service in services:
        result = runner(
            compose_command(compose_file, env_file, project, (service,)),
            RECOVERY_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            raise GuardError(f"compose recovery failed for {service}")


def run_guard(
    *,
    compose_file: Path,
    env_file: Path,
    project: str,
    dry_run: bool,
    runner: Runner = run_command,
) -> int:
    if not host_nvml_healthy(runner):
        emit("host_nvml_unavailable", status="failed")
        return 2

    containers: dict[str, str] = {}
    created_routers: list[str] = []
    for service in MANAGED_SERVICES:
        try:
            container = service_container(project, service, runner)
        except GuardError as exc:
            emit("container_lookup_failed", service=service, error=str(exc))
            return 2
        if not container:
            continue
        containers[service] = container
        if service in ALWAYS_ON_ROUTERS and container_state(container, runner) == "created":
            created_routers.append(service)

    # A created router cannot answer docker exec and may depend on another
    # container that is itself stale. Exclude it from stale-runtime recovery;
    # repair all running dependencies first, then make a bounded start attempt.
    running_containers = {
        service: container for service, container in containers.items()
        if service not in created_routers
    }

    stale: list[str] = []
    for service, container in running_containers.items():
        if not container_nvml_healthy(container, runner):
            stale.append(service)

    if not stale and not created_routers:
        emit("nvml_guard", status="healthy", checked=sorted(containers))
        return 0

    recoverable, blocked = recovery_partition(stale, running_containers, runner)
    if blocked:
        emit("nvml_recovery_deferred", status="deferred", reasons=blocked, services=sorted(blocked))
    if not recoverable and not created_routers:
        return 0
    if dry_run and recoverable:
        emit("nvml_recovery", status="dry_run", reason="container_nvml_lost", services=recoverable)
    elif recoverable:
        emit("nvml_recovery", status="starting", reason="container_nvml_lost", services=recoverable)
        try:
            recover_services(
                recoverable,
                compose_file=compose_file,
                env_file=env_file,
                project=project,
                runner=runner,
            )
        except GuardError as exc:
            emit("nvml_recovery", status="failed", error=str(exc), services=recoverable)
            return 1

        failed: list[str] = []
        for service in recoverable:
            container = service_container(project, service, runner)
            if not container or not container_nvml_healthy(container, runner):
                failed.append(service)
        if failed:
            emit("nvml_recovery", status="verification_failed", services=failed)
            return 1
        emit("nvml_recovery", status="recovered", services=recoverable)

    if created_routers:
        if dry_run:
            emit(
                "router_start", status="dry_run", reason="container_created",
                services=sorted(created_routers),
            )
            return 0
        emit(
            "router_start", status="starting", reason="container_created",
            services=sorted(created_routers),
        )
        try:
            start_created_routers(
                created_routers,
                compose_file=compose_file,
                env_file=env_file,
                project=project,
                runner=runner,
            )
        except GuardError as exc:
            # A dependency may still be reaching health after recreation. The
            # timer will retry; this expected convergence state is not a failed
            # guard service.
            emit(
                "router_start", status="deferred", error=str(exc),
                services=sorted(created_routers),
            )
            return 0
        failed_starts = [
            service for service in created_routers
            if container_state(containers[service], runner) != "running"
            or not container_nvml_healthy(containers[service], runner)
        ]
        if failed_starts:
            emit("router_start", status="verification_deferred", services=failed_starts)
            return 0
        emit("router_start", status="started", services=sorted(created_routers))
    return 0


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-file", type=Path, default=DEFAULT_COMPOSE_FILE)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--lock-file", type=Path, default=DEFAULT_LOCK_FILE)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    if not args.compose_file.is_file():
        emit("configuration_error", status="failed", reason="compose_file_missing")
        return 2
    args.lock_file.parent.mkdir(parents=True, exist_ok=True)
    with args.lock_file.open("w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            emit("nvml_guard", status="skipped", reason="already_running")
            return 0
        return run_guard(
            compose_file=args.compose_file,
            env_file=args.env_file,
            project=args.project,
            dry_run=args.dry_run,
        )


if __name__ == "__main__":
    raise SystemExit(main())
