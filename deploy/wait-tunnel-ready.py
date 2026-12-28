"""One-shot release checks for a dedicated, single-channel tunnel."""
import argparse
from http.client import HTTPConnection, HTTPException
import math
import os
from pathlib import Path
import signal
import subprocess
import time


def read(path):
    conn = HTTPConnection("127.0.0.1", 8080, timeout=2)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200:
            return ""
        return response.read(2_000_000).decode("utf-8", "replace") or "ok"
    finally:
        conn.close()


def recent_poll(metrics, now):
    for line in metrics.splitlines():
        key = line.split("{", 1)[0].split(" ", 1)[0]
        if key == "commands_poll_last_successful_timestamp_seconds":
            try:
                ts = float(line.rsplit(" ", 1)[1])
            except (ValueError, IndexError):
                continue
            if math.isfinite(ts) and 0 <= now - ts <= 60:
                return True
    return False


def idle_count(metrics):
    """Refuse ambiguous, missing, or busy snapshots."""
    wanted = {"commands_queue_length", "dispatcher_worker_pool_occupancy", "commands_polled_total"}
    values = {}
    for line in metrics.splitlines():
        key = line.split("{", 1)[0].split(" ", 1)[0]
        if key in wanted:
            if key in values:
                raise ValueError("Multiple metric series")
            values[key] = float(line.rsplit(" ", 1)[-1])
    if values.keys() != wanted or not recent_poll(metrics, time.time()):
        raise ValueError("Missing tunnel metrics or stale poll")
    count = values.pop("commands_polled_total")
    if any(values.values()) or not count.is_integer() or count < 0:
        raise ValueError("Busy tunnel or invalid counter")
    return count


def worker(parent):
    proc = Path("/proc") / str(parent)
    if (proc / "exe").resolve(strict=True).name != "tunnel-client":
        raise ValueError("Unexpected supervisor")
    children = {int(c) for path in proc.glob("task/*/children") for c in path.read_text().split()}
    if not children:
        return None
    pid, = children
    child = Path("/proc") / str(pid)
    args = (child / "cmdline").read_bytes().split(b"\0")
    root = Path(__file__).resolve().parents[1]
    if (args[1:4] != [b"-m", b"fdu_mcp", b"serve"]
            or any(path.read_text().strip() for path in child.glob("task/*/children"))
            or (child / "cwd").resolve(strict=True) != root
            or not (child / "exe").samefile(root / ".venv/bin/python")):
        raise ValueError("Unexpected stdio process")
    return pid


def reload_idle():
    """Opt-in only during a quiet deployment with stdio failure policy restart."""
    def state(unit, prop):
        return subprocess.check_output(
            ["systemctl", "show", unit, "-p", prop, "--value"], text=True, timeout=3).strip()

    parent = int(state("fudan-mcp-tunnel.service", "MainPID"))
    old = worker(parent)
    if not old or not read("/readyz"):
        raise ValueError("Expected a ready tunnel and a single stdio child")
    fd = os.pidfd_open(old)
    try:
        count = idle_count(read("/metrics"))
        time.sleep(2)
        if (state("fudan-grab.service", "ActiveState") != "inactive"
                or worker(parent) != old or idle_count(read("/metrics")) != count):
            raise ValueError("Activity during preflight, defer deployment")
        start = time.monotonic()
        signal.pidfd_send_signal(fd, signal.SIGTERM)
    finally:
        os.close(fd)
    while time.monotonic() - start < 15:
        time.sleep(.2)
        try:
            new = worker(parent)
            if new and new != old:
                time.sleep(2)
                if worker(parent) == new and read("/readyz"):
                    print(f"stdio replaced after {time.monotonic()-start:.1f}s, tunnel retained")
                    print("Verify a read-only call through the connector before accepting.")
                    return
        except (FileNotFoundError, ProcessLookupError):
            continue
    raise SystemExit("Replacement unconfirmed. Check the service before retrying.")


def main():
    start = time.monotonic()
    ready = False
    while time.monotonic() - start < 75:
        try:
            if read("/readyz"):
                if not ready:
                    print(f"readyz after {time.monotonic()-start:.1f}s", flush=True)
                    ready = True
                if recent_poll(read("/metrics"), time.time()):
                    print(f"poll confirmed after {time.monotonic()-start:.1f}s", flush=True)
                    return
        except (HTTPException, OSError):
            pass
        time.sleep(1)
    raise SystemExit("Tunnel readiness or a recent successful poll was not confirmed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reload-idle-stdio", action="store_true",
                        help="Linux maintenance only. Replace idle stdio child under restart policy.")
    if parser.parse_args().reload_idle_stdio:
        reload_idle()
    else:
        main()
