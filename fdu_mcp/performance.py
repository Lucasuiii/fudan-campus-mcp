"""Bounded local diagnostics. Never store URLs, inputs, response bodies or exceptions."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from math import ceil
from pathlib import Path
import sqlite3
from time import monotonic

from . import parsers

JOURNAL = "performance-v2.sqlite3"
MAX_EVENTS = 2000
MAX_JOURNAL_BYTES = 1024 * 1024
BUSINESS_RESULTS = ("unavailable", "rejected", "unsupported")
NON_ERRORS = ("ok", "empty", "partial", "invalid_input", *BUSINESS_RESULTS)
LIBRARY_PHASES = ("precheck", "startup", "page_load", "session_wait", "uis", "selection", "submit", "receipt")


@dataclass
class Activity:
    launches: int = 0
    browser: bool = False
    requests: int = 0
    network_ms: int = 0
    login_ms: int = 0
    page_cache_hits: int = 0
    in_flight: int = 0
    network_start: float = 0
    network_seconds: float = 0
    phases_ms: dict[str, int] | None = None

    @property
    def network_wall_ms(self):
        return round(self.network_seconds * 1000)


activity = ContextVar("mcp_activity", default=None)


@contextmanager
def measure(login=False):
    stats = activity.get()
    start = monotonic()
    if stats is not None and not login:
        if stats.in_flight == 0:
            stats.network_start = start
        stats.in_flight += 1
    try:
        yield
    finally:
        if stats is not None:
            end = monotonic()
            elapsed = round((end - start) * 1000)
            if login:
                stats.login_ms += elapsed
            else:
                stats.in_flight -= 1
                if stats.in_flight == 0:
                    stats.network_seconds += end - stats.network_start
                stats.requests += 1
                stats.network_ms += elapsed


@contextmanager
def library_phase(name):
    stats = activity.get()
    if stats is None:
        yield
        return
    start = monotonic()
    try:
        yield
    finally:
        if stats.phases_ms is None:
            stats.phases_ms = {}
        elapsed = round((monotonic() - start) * 1000)
        stats.phases_ms[name] = stats.phases_ms.get(name, 0) + elapsed


def record(root, event, *, network_wall_ms=None, phases_ms=None):
    if not root.is_dir():
        return
    with closing(sqlite3.connect(root / JOURNAL, timeout=.1)) as db, db:
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={MAX_JOURNAL_BYTES // page_size}")
        db.execute("""CREATE TABLE IF NOT EXISTS calls(
            id INTEGER PRIMARY KEY, tool TEXT, at TEXT, status TEXT, ms INTEGER,
            queue INTEGER, bytes INTEGER, mode TEXT, launches INTEGER,
            requests INTEGER, network INTEGER, login INTEGER)""")
        db.execute("DELETE FROM calls WHERE id <= (SELECT max(id) FROM calls) - ? + 1", (MAX_EVENTS,))
        row_id = db.execute("INSERT INTO calls VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)", event).lastrowid
        if network_wall_ms is not None and event[8] > 1:
            # Old releases use positional INSERTs. Preserve the calls table verbatim.
            db.execute("CREATE TABLE IF NOT EXISTS network_wall(id INTEGER PRIMARY KEY, ms INTEGER)")
            db.execute("""CREATE TRIGGER IF NOT EXISTS expire_network_wall AFTER DELETE ON calls
                        BEGIN DELETE FROM network_wall WHERE id=OLD.id; END""")
            db.execute("INSERT INTO network_wall VALUES(?,?)", (row_id,network_wall_ms))
        if phases_ms and event[0] in ("fudan_library_seats", "fudan_library_book_seat"):
            # Two rows at most. Leave the old positional INSERT and summary path intact.
            columns = ", ".join(f"{key} INTEGER" for key in LIBRARY_PHASES)
            db.execute(f"CREATE TABLE IF NOT EXISTS library_timing(tool TEXT PRIMARY KEY, id INTEGER, {columns})")
            db.execute("""CREATE TRIGGER IF NOT EXISTS expire_library_timing AFTER DELETE ON calls
                        WHEN OLD.tool IN ('fudan_library_seats','fudan_library_book_seat')
                        BEGIN DELETE FROM library_timing WHERE tool=OLD.tool AND id=OLD.id; END""")
            values = (event[0], row_id, *(phases_ms.get(key) for key in LIBRARY_PHASES))
            marks = ",".join("?" for _ in values)
            db.execute(f"INSERT OR REPLACE INTO library_timing VALUES({marks})", values)
        if row_id % 64 == 1:
            db.execute("DELETE FROM calls WHERE at < ?", (cutoff(30),))


def cutoff(days):
    return (datetime.now(parsers.TZ) - timedelta(days=days)).isoformat(timespec="seconds")


def _summary(db, since):
    # Keep bursts of full event history out of the default health response.
    marks = ",".join("?" for _ in NON_ERRORS)
    rows = db.execute(f"""WITH totals AS (
        SELECT tool, max(id) last_id, count(*) n, avg(ms) mean,
            sum(CASE WHEN status IN ({marks}) THEN 0 ELSE 1 END) errors,
            max(CASE WHEN status IN ('ok','empty') AND mode NOT IN ('cache','shared_cache','joined')
                THEN id END) good_id
        FROM calls WHERE at>=? GROUP BY tool)
        SELECT t.tool, t.at, t.status, t.ms, t.queue, t.bytes, t.mode, a.n, a.mean, a.errors, g.at
        FROM totals a JOIN calls t ON t.id=a.last_id LEFT JOIN calls g ON g.id=a.good_id
        ORDER BY t.id DESC""", (*NON_ERRORS, since))
    return {name: dict(at=at, status=status, ms=ms, queue_ms=queue, bytes=size, mode=mode,
                       calls=n, mean_ms=round(mean), errors=errors, last_ok=good)
            for name, at, status, ms, queue, size, mode, n, mean, errors, good in rows}


def _timing_groups(live):
    """Durations for successful calls with a known previous execution of this tool."""
    groups = defaultdict(list)
    previous = None
    for row in reversed(live):
        if row[2] == "invalid_input":
            continue
        try:
            at = datetime.fromisoformat(row[1])
            if previous and row[2] in ("ok", "empty"):
                gap = (at - previous).total_seconds() - row[3] / 1000
                if gap >= -1:  # old entries have only second resolution
                    groups["after_idle" if gap >= 60 else "repeat"].append(row)
            previous = at
        except (ValueError, TypeError, OverflowError):
            previous = None
    result = {}
    for label, group in groups.items():
        timings = sorted(max(0, r[3] - r[4]) for r in group)
        last = group[-1]
        result[label] = dict(calls=len(group), last_ms=last[3], mode=last[6], login_ms=last[10],
                             p50_ms=timings[ceil(len(group)*.5)-1], p95_ms=timings[ceil(len(group)*.95)-1],
                             login_calls=sum(r[10] > 0 for r in group))
    return result


def history(root, days=None):
    path = root / JOURNAL
    if not path.exists():
        return {}
    rows = defaultdict(list)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.1)) as db:
        if days is None:
            return _summary(db, cutoff(30))
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        elapsed = "(SELECT ms FROM network_wall WHERE id=calls.id)" if "network_wall" in tables else "NULL"
        phases = {}
        if "library_timing" in tables:
            for name, ident, *times in db.execute("SELECT * FROM library_timing"):
                phases[name, ident] = {k: v for k, v in zip(LIBRARY_PHASES, times) if v is not None}
        for row in db.execute(f"""SELECT tool,at,status,ms,queue,bytes,mode,launches,requests,network,login,
                                CASE WHEN requests<=1 THEN network ELSE {elapsed} END, id
                                FROM calls WHERE at>=? ORDER BY id DESC""", (cutoff(days or 30),)):
            rows[row[0]].append(row)
    result = {}
    for name, events in rows.items():
        last = events[0]
        live = [r for r in events if r[6] not in ("cache", "shared_cache", "joined", "queue")]
        success = ("ok", "empty")
        info = dict(zip(("at","status","ms","queue_ms","bytes","mode"), last[1:7]))
        info.update(calls=len(events), mean_ms=round(sum(r[3] for r in events)/len(events)),
                    errors=sum(r[2] not in NON_ERRORS for r in events),
                    last_ok=next((r[1] for r in events if r[2] in success and r[6] not in
                                  ("cache","shared_cache","joined")), None))
        if days:
            timings = sorted(max(0, r[3]-r[4]) for r in live)
            if live:
                event = live[0]
                info["last_live"] = dict(at=event[1], total_ms=event[3], queue_ms=event[4],
                                         browser_launches=event[7], requests=event[8],
                                         network_ms=event[9], login_ms=event[10])
                if event[11] is not None:
                    info["last_live"]["network_wall_ms"] = event[11]
                if (name, event[12]) in phases:
                    info["last_live"]["phases_ms"] = phases[name, event[12]]
                info["login_calls"] = sum(r[10] > 0 for r in live)
            info.update(_timing_groups(live))
            hits = sum(r[6] in ("cache","shared_cache") for r in events)
            info.update(live_calls=len(live), cache_hits=hits, cache_pct=round(100*hits/len(events),1),
                        joined=sum(r[6]=="joined" for r in events),
                        partial=sum(r[2]=="partial" for r in events),
                        invalid=sum(r[2]=="invalid_input" for r in events),
                        queue_max_ms=max(r[4] for r in events), max_bytes=max(r[5] for r in events),
                        browser_launches=sum(r[7] for r in events),
                        http_calls=sum(r[6]=="http" for r in live),
                        tracked_requests=sum(r[8] for r in events),
                        tracked_network_ms=sum(r[9] for r in events),
                        tracked_login_ms=sum(r[10] for r in events),
                        last_error=next(({"status":r[2],"at":r[1]} for r in events
                                         if r[2] not in NON_ERRORS),None))
            business = Counter(r[2] for r in events if r[2] in BUSINESS_RESULTS)
            if business:
                info["business_results"] = dict(business)
            if timings:
                info.update(p50_ms=timings[ceil(len(timings)*.5)-1],
                            p95_ms=timings[ceil(len(timings)*.95)-1], max_ms=timings[-1])
        result[name] = info
    return result


def task_counts(root):
    """Health must not join the task writer, create files or migrate legacy data."""
    from . import grab
    if hasattr(grab, "readonly_store"):
        with grab.readonly_store(root) as db:
            if db is None:
                return dict(Counter(task.status for task in grab.legacy_tasks(root)))
            counts = dict(db.execute("""
                SELECT json_extract(payload, '$.status') AS state, count(*)
                FROM tasks GROUP BY state"""))
            if not all(isinstance(state, str) and state for state in counts):
                raise ValueError("Missing task state")
            return counts
    db_path = root / "tasks.sqlite3"
    if db_path.is_file():
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
            counts = dict(db.execute("""
                SELECT json_extract(payload, '$.status') AS state, count(*)
                FROM tasks GROUP BY state"""))
            if not all(isinstance(state, str) and state for state in counts):
                raise ValueError("Missing task state")
            return counts
    legacy = root / "tasks.json"
    if not legacy.is_file():
        return {}
    raw = json.loads(legacy.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Invalid task list")
    return dict(Counter(grab.Task.model_validate(item).status for item in raw))


def service_memory():
    """Only report this service cgroup, never the whole host."""
    info = {"service_memory_kib": None}
    try:
        path = Path("/proc/self/cgroup").read_text().split("0::/",1)[1].splitlines()[0]
        if path.endswith(".service"):
            root = Path("/sys/fs/cgroup") / path
            info["service_memory_kib"] = int((root / "memory.current").read_text()) // 1024
            for line in (root / "memory.stat").read_text().splitlines():
                key, _, value = line.partition(" ")
                if key in {"anon", "file", "kernel"}:
                    info[f"service_{key}_kib"] = int(value) // 1024
    except (OSError, IndexError, ValueError):
        pass
    return info
