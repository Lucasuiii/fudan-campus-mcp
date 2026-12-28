"""On-demand resource controls. No worker, timer or host-wide process operations."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from time import monotonic

from . import parsers

LOW_MIB = 240
CRITICAL_MIB = 160
managed = ContextVar("mcp_managed", default=False)
index_cache_only = ContextVar("mcp_index_cache_only", default=False)
COOLDOWN_MESSAGE = "该查询连续三次连接失败，已暂缓请求，请 20 秒后再试。"
refreshing = ContextVar("mcp_refreshing", default=False)


def available_mib():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def low():
    n = available_mib()
    return n is not None and n < LOW_MIB


def allow_launch():
    if managed.get():
        n = available_mib()
        if n is not None and n < CRITICAL_MIB:
            raise parsers.SourceError("request_failed", "服务器可用内存不足，未启动浏览器。请稍后再查。")


@asynccontextmanager
async def slot(root, group, count=1):
    """Use fixed local OS locks; process exit automatically releases each lease."""
    if os.name != "posix" or not root.is_dir():
        yield
        return
    import fcntl
    guard = None
    try:
        while guard is None:
            for i in range(count):
                candidate = (root / f"{group}-{i}.lock").open("a+b")
                try:
                    fcntl.flock(candidate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    candidate.close()
                except BaseException:
                    candidate.close()
                    raise
                else:
                    guard = candidate
                    break
            if guard is None:
                await asyncio.sleep(.075)
        yield
    finally:
        if guard is not None:
            guard.close()


class Backoff:
    """Three consecutive transient failures within 60 seconds pause that tool for 20 s."""
    def __init__(self):
        self.failures = {}
        self.until = {}

    def blocked(self, name):
        return self.until.get(name, 0) > monotonic()

    def observe(self, name, status):
        if status != "request_failed":
            self.failures.pop(name, None)
            self.until.pop(name, None)
            return
        now = monotonic()
        recent = [t for t in self.failures.get(name, ()) if now - t < 60]
        recent.append(now)
        if len(recent) >= 3:
            self.until[name] = now + 20
            self.failures.pop(name, None)
        else:
            self.failures[name] = recent


QUEUE_SECONDS = 15.0
READ_SECONDS = 45.0
READ_LONG_SECONDS = 75.0
_queue = ContextVar("mcp_queue", default=None)


class WaitBudget:
    def __init__(self):
        self.remaining = QUEUE_SECONDS

    @asynccontextmanager
    async def wait(self):
        start = monotonic()
        if self.remaining <= 0:
            raise TimeoutError
        try:
            async with asyncio.timeout(self.remaining):
                yield
        finally:
            self.remaining -= monotonic() - start


@contextmanager
def request_budget():
    token = _queue.set(WaitBudget())
    try:
        yield
    finally:
        _queue.reset(token)


def wait_budget():
    budget = _queue.get()
    return budget.wait() if budget else asyncio.timeout(QUEUE_SECONDS)
