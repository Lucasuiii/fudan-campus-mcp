"""One process-local, snapshot-bound directory. No content, grades or credentials."""
from contextvars import ContextVar
from hashlib import sha256
from time import monotonic
from typing import NamedTuple
import unicodedata

TTL = 90
MAX_COURSES = 128
MAX_CHARS = 32768

enabled: ContextVar[bool] = ContextVar("fdu_course_index_enabled", default=False)


class Course(NamedTuple):
    course_id: str
    title: str
    course_code: str | None


_entry = None
_titles = None


def matches(keyword, *values):
    def normalize(text):
        return unicodedata.normalize("NFKC", text or "").casefold().strip()
    key = normalize(keyword)
    return any(key in normalize(value) for value in values)


def key(root, snapshot):
    if enabled.get():
        return root, sha256(snapshot).digest()


def forget(owner):
    global _entry
    if _entry and _entry[0] == owner:
        _entry = None
    clear_assignments(owner)


def remember(owner, items):
    global _entry
    if owner is None:
        return
    if _entry and _entry[0] == owner:
        _entry = None
    if not items or len(items) > MAX_COURSES:
        return
    refs = tuple(Course(c.course_id, c.title, c.course_code) for c in items)
    if sum(len(c.title) + len(c.course_code or "") for c in refs) <= MAX_CHARS:
        _entry = owner, monotonic() + TTL, refs


def rotate(previous, current):
    global _entry, _titles
    if _entry and _entry[0] == previous and current:
        _entry = (current, *_entry[1:])
    if _titles and _titles[0] == previous and current:
        _titles = (current, *_titles[1:])


def lookup(owner):
    global _entry
    if _entry and monotonic() >= _entry[1]:
        _entry = None
    if _entry and _entry[0] == owner:
        return _entry[2]
    return ()


def clear_assignments(owner):
    global _titles
    if _titles and _titles[0] == owner:
        _titles = None


def assignment_refs(course, items):
    """Build just the bounded ID/title pairs, without publishing them yet."""
    if not items or len(items) > 128 or any(i.course_id != course or i.kind != "assignment" for i in items):
        return
    if sum(len(i.title) + len(i.id) for i in items) <= 16384:
        return tuple((i.id, i.title) for i in items)


def remember_refs(owner, course, refs):
    global _titles
    if owner is None:
        return
    clear_assignments(owner)
    if refs:
        _titles = owner, monotonic() + 60, course, refs


def remember_assignments(owner, course, items):
    remember_refs(owner, course, assignment_refs(course, items))


def assignment(owner, course, keyword):
    global _titles
    if _titles and monotonic() >= _titles[1]:
        _titles = None
    if not _titles or _titles[0] != owner or _titles[2] != course or not keyword.strip():
        return None
    candidates = [ref for ref in _titles[3] if matches(keyword, ref[1])]
    return candidates[0] if len(candidates) == 1 else None
