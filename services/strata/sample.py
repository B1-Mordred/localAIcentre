"""Read-only, bounded host sampler for one B1 Compact run on cgroup v2.

Start immediately before measure.py and stop with Ctrl-C after all cases.
Records cgroup file cache separately; memory.current is not model RSS.
"""
import argparse
import csv
import json
import platform
from pathlib import Path
import subprocess
import time

MIB = 1024 ** 2
CONTAINER = "b1-ai-hub-strata-1"


def system_details():
    """Keep enough run provenance for later reuse without reading container env or credentials."""
    def command(*args):
        return subprocess.check_output(args, text=True, timeout=12).strip()

    cpu = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
               if line.startswith("model name"))
    gpu = command("nvidia-smi", "-i", "0", "--format=csv,noheader,nounits",
                  "--query-gpu=name,driver_version,memory.total,compute_cap")
    name, driver, mib, sm = next(csv.reader([gpu], skipinitialspace=True))
    # Explicit allowlist: don't retain prompts, tokens, mount paths or arbitrary settings.
    runtime = command("docker", "exec", CONTAINER, "python", "-B", "-c", """
import hashlib, json
from pathlib import Path
profile = Path('/prepared/compact.json').read_bytes()
config = json.loads(profile)
args = config['args']
engine = json.loads(Path('/opt/strata/engine/BUILD.json').read_text())
print(json.dumps({
    'model_id': config['model_name'],
    'revision': json.loads(Path('/app/compact.manifest.json').read_text())['version'],
    'engine_version': engine['version'], 'cuda': engine['cuda'],
    'control_version': Path('/opt/strata/control/VERSION').read_text().strip(),
    'profile_sha256': hashlib.sha256(profile).hexdigest(),
    'configured_mtp_mode': config.get('qwen4_mtp_mode'),
    'configured_spec': config.get('qwen4_mtp_spec'),
    'kv_grow': '--kv-grow' in args,
    'kv_auto_resident': config.get('env', {}).get('STRATA_KV_AUTO_RESIDENT'),
    'engine_options': {k: args[args.index(k) + 1] for k in (
        '--max-context', '--kv', '--prefill', '--pool-workers', '--ram-keep-gib',
        '--vram-reserve-mib', '--ple-io', '--expert-cache') if k in args},
}))
""")
    return dict(kernel=platform.release(), cpu=cpu, gpu=name, driver=driver, gpu_total_mib=int(mib),
                compute_capability=sm, host_ram_mib=round(counters(Path("/proc/meminfo"))["MemTotal"]/1024),
                image=command("docker", "inspect", "-f", "{{.Image}}", CONTAINER),
                strata=json.loads(runtime))


def counters(path):
    return {key.rstrip(":"): int(value) for key, value, *_ in (
        line.split() for line in path.read_text().splitlines())}


def sample(group, gpu):
    ts = time.time()
    host = counters(Path("/proc/meminfo"))
    mem = counters(group / "memory.stat")
    events = counters(group / "memory.events")
    cpu = counters(group / "cpu.stat")
    used, free, temp, util, watts = [float(val.strip()) if val.strip().replace(".", "", 1).isdigit() else None
                                     for val in gpu.split(",")]
    io = (group / "io.stat").read_text().splitlines()
    fields = [kv for line in io for kv in line.split()[1:] if kv.startswith("rbytes=")]
    return dict(utc_s=round(ts, 3), gpu_used_mib=used, gpu_free_mib=free, gpu_temp_c=temp,
                gpu_util_pct=util, gpu_watts=watts, host_available_mib=round(host["MemAvailable"]/1024),
                host_swap_used_mib=round((host["SwapTotal"]-host["SwapFree"])/1024),
                container_mib=round(int((group/"memory.current").read_text())/MIB),
                anon_mib=round(mem["anon"]/MIB), file_mib=round(mem["file"]/MIB),
                swap_mib=round(int((group/"memory.swap.current").read_text())/MIB),
                cpu_us=cpu["usage_usec"], read_mib=round(sum(int(kv.split("=")[1]) for kv in fields)/MIB),
                major_faults=mem["pgmajfault"], oom_kills=events["oom_kill"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=3600)
    args = parser.parse_args()
    pid = int(subprocess.check_output(["docker", "inspect", "-f", "{{.State.Pid}}",
                                      CONTAINER], text=True).strip())
    path = Path(f"/proc/{pid}/cgroup").read_text().strip().split("::")[1].lstrip("/")
    group = Path("/sys/fs/cgroup") / path
    if not path or not (group / "memory.current").is_file():
        raise RuntimeError("expected a running Strata container with a cgroup v2 memory controller")
    # A Docker restart can re-create the same cgroup path with reset counters.
    # Track the init process as well as that directory; neither ID goes into the report.
    def identity():
        return group.stat().st_ino, Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    original = identity()
    details = system_details()
    stop_at = time.monotonic() + min(args.seconds, 10800)
    cmd = ["nvidia-smi", "-i", "0", "-lms", "500", "--format=csv,noheader,nounits",
           "--query-gpu=memory.used,memory.free,temperature.gpu,utilization.gpu,power.draw"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as proc:
        try:
            for line in proc.stdout:
                if line.count(",") == 4:
                    point = sample(group, line)
                    if identity() != original:
                        raise RuntimeError("Strata restarted; discard the interrupted run")
                    if details is not None:
                        point["system"] = details
                        details = None
                    print(json.dumps(point), flush=True)
                if time.monotonic() >= stop_at:
                    break
        except KeyboardInterrupt:
            pass
        finally:
            proc.terminate()


if __name__ == "__main__":
    main()
