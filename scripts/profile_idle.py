"""Sample Docker resource usage without reading container environments or logs."""

import argparse
import json
import platform
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from statistics import fmean

INSPECT = (
    "{{.Name}}\t{{.RestartCount}}\t{{.State.Status}}\t"
    '{{if .Config.Healthcheck}}{{printf "%d" .Config.Healthcheck.Interval}}{{end}}\t'
    "{{if .State.Health}}{{.State.Health.Status}}"
    "{{range .State.Health.Log}} {{.Start.UnixNano}}:{{.End.UnixNano}}{{end}}{{end}}"
)
MEMORY_UNITS = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "TiB": 2**40}


def docker(*args):
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=20, check=False
    )
    if result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed. Verify the daemon and selected containers.")
    return result.stdout.rstrip("\r\n")


def inspect(containers):
    result = {}
    for row in docker("inspect", "--format", INSPECT, *containers).splitlines():
        name, restarts, status, interval, health = row.split("\t")
        probe = health.split()
        result[name.lstrip("/")] = {
            "restarts": int(restarts),
            "status": status,
            "health_interval_seconds": int(interval or 0) / 1e9,
            "health_status": probe[0] if probe else None,
            "recent_probe_ms": [
                (int(end) - int(start)) / 1e6
                for start, end in (pair.split(":") for pair in probe[1:])
            ],
        }
    return result


def samples(containers):
    result = {}
    for line in docker("stats", "--no-stream", "--format", "{{json .}}", *containers).splitlines():
        row = json.loads(line)
        memory = row["MemUsage"].partition(" / ")[0]
        unit = memory.lstrip("0123456789.")
        result[row["Name"]] = {
            "cpu_percent": float(row["CPUPerc"].rstrip("%")),
            "memory_bytes": round(float(memory.removesuffix(unit)) * MEMORY_UNITS[unit]),
            "pids": int(row["PIDs"]),
        }
    return result


def host_cpu():
    stats = Path("/proc/stat")
    if not stats.is_file():
        return None
    fields = stats.read_text().splitlines()[0].split()
    values = list(map(int, fields[1:9]))
    return sum(values), values[3] + values[4]


def summarize(observations):
    summary = {}
    for entry in observations:
        for name, metrics in entry["containers"].items():
            summary.setdefault(name, []).append(metrics)
    return {
        name: {
            "samples": len(points),
            "mean_cpu_percent": fmean(p["cpu_percent"] for p in points),
            "peak_cpu_percent": max(p["cpu_percent"] for p in points),
            "mean_memory_mib": fmean(p["memory_bytes"] for p in points) / 2**20,
            "peak_memory_mib": max(p["memory_bytes"] for p in points) / 2**20,
            "peak_pids": max(p["pids"] for p in points),
        }
        for name, points in sorted(summary.items())
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--project")
    selector.add_argument("--containers", nargs="+")
    parser.add_argument("--duration", type=float, default=120)
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 0 < args.interval <= args.duration < float("inf"):
        parser.error("Require 0 < interval <= duration.")
    containers = (
        args.containers
        or docker(
            "ps",
            "--filter",
            f"label=com.docker.compose.project={args.project}",
            "--format",
            "{{.Names}}",
        ).splitlines()
    )
    if not containers or any(name.startswith("-") for name in containers):
        parser.error("Select running Docker containers by name or project.")
    before = inspect(containers)
    engine = docker(
        "info", "--format", "{{.ServerVersion}} {{.OperatingSystem}} {{.NCPU}} {{.MemTotal}}"
    )
    started_at = datetime.now(UTC)
    cpu_before = host_cpu()
    start = time.monotonic()
    observations = []
    while (offset := time.monotonic() - start) < args.duration:
        measurements = samples(containers)
        observations.append(
            {
                "seconds": round(time.monotonic() - start, 3),
                "containers": measurements,
            }
        )
        remaining = min(args.duration, offset + args.interval) - (time.monotonic() - start)
        time.sleep(max(0, remaining))
    duration = time.monotonic() - start
    cpu_after = host_cpu()
    host_percent = None
    if cpu_before and cpu_after and cpu_after[0] > cpu_before[0]:
        host_percent = 100 * (1 - (cpu_after[1] - cpu_before[1]) / (cpu_after[0] - cpu_before[0]))
    summary = summarize(observations)
    report = {
        "started_at": started_at.isoformat(),
        "duration_seconds": duration,
        "requested_interval_seconds": args.interval,
        "sampler_platform": platform.platform(),
        "docker_engine_os_cpus_memory": engine,
        "linux_host_busy_percent": host_percent,
        "before": before,
        "after": inspect(containers),
        "summary": summary,
        "observations": observations,
    }
    print(f"{duration:.1f}s sampled. Linux host CPU percent: {host_percent}")
    for name, row in summary.items():
        print(
            f"{name:36} CPU {row['mean_cpu_percent']:6.2f}% mean "
            f"{row['peak_cpu_percent']:6.2f}% peak  RAM {row['mean_memory_mib']:6.1f} MiB mean"
        )
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
