"""Bounded list cache. No grades, personal schedules, coursework or raw keys."""
import asyncio
from contextlib import AsyncExitStack, closing, suppress
import hashlib
import json
from datetime import datetime
from . import browser, parsers, performance, runtime
import sqlite3
from time import time

NAMES = {"fudan_jw_notices", "fudan_school_notices"}
ACADEMIC = {"fudan_jw_semesters": 21600, "fudan_jw_teaching_week": 1800,
            "fudan_jw_lessons": 300, "fudan_jw_syllabus": 3600}
PUBLIC = {**dict.fromkeys(NAMES, 90), "fudan_library_occupancy": 10}
TTL = {**PUBLIC, **ACADEMIC}
REFRESHABLE = NAMES | set(ACADEMIC)
DATABASE = "public-notices-v1.sqlite3"
MAX_BYTES = 32768
MAX_KEYS = 24
MAX_DATABASE_BYTES = 1536 * 1024


def indexed(name, arguments):
    return name == "fudan_jw_notices" or (
        name == "fudan_school_notices" and (arguments or {}).get("source") is not None)


def academic_scope(root):
    """Only share catalog entries for the same profile, route and Shanghai date."""
    try:
        stamp = (*browser.profile_identity(root), datetime.now(parsers.TZ).date())
    except OSError:
        return None
    return hashlib.sha256(repr(stamp).encode()).hexdigest()


def scope_for(root, name):
    return academic_scope(root) if name in ACADEMIC else "public"


def exchange(root, key, text=None, ttl=0, *, invalidate=False, scope=None, seed=False):
    name, args = key
    if name not in TTL or not root.is_dir():
        return
    current = scope_for(root, name)
    if not current or (scope is not None and current != scope):
        return
    path = root / DATABASE
    digest = current + ":" + hashlib.sha256((name + args).encode()).hexdigest()
    now = time()
    if seed and (text is None or len(text.encode()) > MAX_BYTES):
        return
    if invalidate or (text is not None and len(text.encode()) > MAX_BYTES):
        if path.is_file():
            with closing(sqlite3.connect(path, timeout=.05)) as db, db:
                db.execute("DELETE FROM cache WHERE digest=?", (digest,))
        return
    if text is None:
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.05)) as db:
                row = db.execute("SELECT body FROM cache WHERE digest=? AND expires>? AND expires<=?",
                                 (digest, now, now+ttl)).fetchone()
                if row:
                    data = json.loads(row[0])
                    if isinstance(data, dict) and data.get("status")=="ok" and data.get("fetched_at"):
                        return row[0], data
        return
    with closing(sqlite3.connect(path, timeout=0 if seed else .05)) as db, db:
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={MAX_DATABASE_BYTES // page_size}")
        db.execute("CREATE TABLE IF NOT EXISTS cache(digest TEXT PRIMARY KEY, expires REAL, body TEXT)")
        if seed:
            # Never replace a live entry, slide its expiry or evict another key.
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM cache WHERE digest=? AND expires>?", (digest, now)).fetchone():
                return
            if db.execute("SELECT count(*) FROM cache WHERE expires>?", (now,)).fetchone()[0] >= MAX_KEYS:
                return
        db.execute("DELETE FROM cache WHERE expires<=? OR digest=?", (now, digest))
        db.execute("DELETE FROM cache WHERE rowid IN (SELECT rowid FROM cache ORDER BY rowid DESC LIMIT -1 OFFSET ?)",
                   (MAX_KEYS - 1,))
        db.execute("INSERT INTO cache VALUES(?,?,?)", (digest, now+ttl, text))


def key_slot(root, key):
    # A bounded number of stripes avoids leaving one file per query.
    stripe = hashlib.sha256(repr(key).encode()).digest()[0] % 16
    return runtime.slot(root, f"list-{stripe}")


async def read_index(name, identity, refresh, model, load):
    """Share only parsed public indexes. Failed loads never renew old data."""
    if not runtime.managed.get() or name not in NAMES:
        return await load()
    root = browser.state_dir()
    key = (name, "index-v1:" + identity)

    async def lookup():
        if not refresh:
            with suppress(sqlite3.Error, OSError, ValueError, TypeError):
                hit = await asyncio.to_thread(exchange, root, key, ttl=TTL[name])
                if hit:
                    page = model.model_validate(hit[1])
                    stats = performance.activity.get()
                    if stats is not None:
                        stats.page_cache_hits += 1
                    return page

    page = await lookup()
    if page is not None:
        return page
    if runtime.index_cache_only.get():
        # Apply to every page, before acquiring a lease or opening a client.
        raise parsers.SourceError("request_failed", runtime.COOLDOWN_MESSAGE)
    async with AsyncExitStack() as leases:
        async with runtime.wait_budget():
            await leases.enter_async_context(key_slot(root, key))
        page = await lookup()
        if page is not None:
            return page
        page = await load()
        with suppress(sqlite3.Error, OSError):
            await asyncio.to_thread(exchange, root, key, page.model_dump_json(), TTL[name],
                                    invalidate=not page.items)
        return page


def count(root):
    path = root / DATABASE
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.05)) as db:
        return db.execute("""SELECT count(*) FROM cache WHERE expires>?
                          AND (digest LIKE 'public:%' OR digest LIKE ?)""",
                          (time(), (academic_scope(root) or "-") + ":%")).fetchone()[0]
