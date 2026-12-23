"""When the dashboard's numbers go stale: once a day, at the first visit.

Asked for on 2026-09-26: load once, then keep it for the whole day, so every
visit after the first is instant.  So there is no timed refresh any more.  The
first run of each business day finds numbers read on an earlier day and starts
reading new ones, which take their place when they are all there (see `refresh`);
every other run that day is a cache hit.  The ↻ in the freshness bar asks for new
numbers at any time.

Everything here lives in an IMPORTED module on purpose.  Streamlit re-executes
the main script from scratch on every rerun, so module-level state in app.py —
a lock, a flag — is recreated each time and shared by no one.  The old
refresh watchdog kept its "single-flight across sessions" lock there, and it
never protected anything.
"""
from __future__ import annotations

import functools
import hashlib
import inspect
import logging
import sys
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import streamlit as st

logger = logging.getLogger(__name__)

# The business day the team works in.  Streamlit Cloud runs on UTC, so without
# this the day would turn over at 01:00 or 02:00 local time.
try:
    TZ = ZoneInfo("Europe/Rome")
except ZoneInfoNotFoundError:
    logger.warning("Europe/Rome is unknown on this host; the daily reload uses UTC")
    TZ = timezone.utc

# TTL for every cache that is NOT persisted to disk.  Not what refreshes the
# numbers — the daily rollover clears everything explicitly — only a backstop
# bounding how stale a derived frame could get if that ever failed.  A day
# long, so no cache can expire in the middle of one.
DAY_TTL = 24 * 3600
# What is computed from the downloads is dropped with them, and it is what the page shows
# until the next ones are there: a day's TTL ran out over every weekend.
COMPUTED_TTL = 7 * DAY_TTL

_ROLLOVER_LOCK = threading.Lock()


# The moment the next stamp has to say: numbers read beside the ones on the page are of
# when their reading began, not of when they took their place.
_next_stamp: list[float] = []


@st.cache_data(show_spinner=False, persist="disk")
def stamp() -> float:
    """Wall-clock time the current cached numbers were fetched.

    Persisted with the TestRail payloads it describes, so a restart cannot
    re-label day-old numbers "Updated just now".  No `ttl`: Streamlit ignores
    it on persisted caches (and logs a warning saying so on every boot).
    """
    return _next_stamp.pop() if _next_stamp else time.time()


def relative_time(ts: float) -> str:
    """Human "time ago" for a data-freshness caption."""
    delta = max(0.0, time.time() - ts)
    if delta < 45:
        return "just now"
    if delta < 3600:
        return f"{round(delta / 60)}m ago"
    if delta < 86400:
        return f"{round(delta / 3600)}h ago"
    return f"{round(delta / 86400)}d ago"


def as_of(ts: float) -> str:
    """The moment itself — "21 Dec 2026, 09:05 CET" — in the team's time zone.
    The month is spelled here, not by `%b`: that one follows the host's locale."""
    t = datetime.fromtimestamp(ts, TZ)
    month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
             "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[t.month - 1]
    return f"{t.day} {month} {t.year}, {t:%H:%M} {t.tzname()}"


# ── is it ready? ──────────────────────────────────────────────────────────────
# {scope: the stamp of its numbers this PROCESS has loaded and computed}.  A scope at a
# time, because a process that has just started loads the Website first: Mobile App, with
# suites of its own, passed for loaded as soon as the Website was, and whoever opened it
# in the next minutes read the Website's table under its name (2026-12-24).  It used to be a
# flag of each session, so everybody's first visit went through the loader's path
# with the numbers already there, and the page drew itself as if they were not.  A
# module global is the right lifetime twice over: every session shares it, and it
# goes with the module when a deploy reloads `src/` — which is exactly when the
# computed numbers are dropped and the loader is needed again.
TESTRAIL_SCOPES = ("website", "mobile_app")
_ready_for: dict[str, float] = {}


def is_ready(scope: str = "website") -> bool:
    """Whether the numbers of *scope* are loaded in this process, for the current stamp.
    A clear moves the stamp, and sends EVERY open session back through the visible
    loader.  A scope with a source of its own is ready once that has been read."""
    if scope in OWN_SOURCE:
        return read_at(scope) is not None
    return scope in _ready_for and _ready_for[scope] == stamp()


def mark_ready(scope: str) -> None:
    _ready_for[scope] = stamp()


# When the scopes with a source of their own were last read: Martech (a plan on
# another TestRail instance) and Next Gen (BrowserStack).  Neither is part of the
# day's load, so the stamp is not theirs — and neither has to wait for that load.
OWN_SOURCE = ("martech", "next_gen")
_own_reads: dict[str, float] = {}


def note_read(scope: str, ts: float | None) -> None:
    """Record when *scope*'s own source was read, or None after a failed read."""
    if ts is None:
        _own_reads.pop(scope, None)
    else:
        _own_reads[scope] = ts


def read_at(scope: str) -> float | None:
    """When the numbers shown under *scope* were read; None when they were not."""
    return _own_reads.get(scope) if scope in OWN_SOURCE else stamp()


def business_day(ts: float) -> date:
    return datetime.fromtimestamp(ts, TZ).date()


def clear_everything(read_at: float | None = None) -> None:
    """Forget every cached number, so the next run reloads from TestRail.  Given the
    moment new ones were read, that is what they are stamped with.

    `st.cache_data.clear()` rather than a list of caches.  The ↻ button and
    the old watchdog each kept a hand-written list, the two had drifted apart,
    and neither cleared the Production Sanity run or the tile downloads — after
    a refresh the tiles showed new counts while their CSV held the old rows.
    """
    from . import testrail_client as tr  # lazy: testrail_client imports DAY_TTL

    st.cache_data.clear()
    tr.reset_warm_state()
    if read_at is not None:
        _next_stamp[:] = [read_at]
        stamp()


def _forget_own_source(scope: str) -> None:
    """Have *scope*'s own source read again by the next run that asks for it."""
    from . import martech, nextgen_bs  # lazy: both import DAY_TTL
    {"martech": martech, "next_gen": nextgen_bs}[scope].forget()
    note_read(scope, None)


def ask_for_new(scope: str) -> None:
    """The ↻: new numbers for what is on the page.  Next Gen and Martech are read again
    on the spot, in seconds, and nothing else is; it used to clear the whole dashboard,
    so a ↻ pressed there left the next visitor of the Website a quarter of an hour of
    loading.  TestRail's stay on the page while new ones are read (see `refresh`)."""
    from . import refresh  # lazy: it imports this module
    if scope in OWN_SOURCE:
        _forget_own_source(scope)
    elif is_ready(scope):
        refresh.start()
    else:
        clear_everything()


# ── computed caches ───────────────────────────────────────────────────────────
# Two kinds of cache: what was DOWNLOADED (TestRail and Jira payloads, the
# stamp) and what the dashboard COMPUTES from it.  Streamlit keys a cache on
# its own function's source, so a change to logic it CALLS — a rule, an
# expansion — never reached it: the old numbers stayed until the next full
# reload (three times in two weeks, the last on Trekpleister, 2026-10-13).
# Computed caches are declared with `computed_cache`, which keeps each value under
# the version of the code that computed it: the new logic recomputes from the payloads
# already downloaded instead of waiting for a ~13-minute reload.  Clearing them on a
# deploy was not enough: a run of the old code still going put its result back, and the
# new page read it (2026-12-22, a list of checks the new code did not have).
def _code_version() -> str:
    digest = hashlib.sha1(usedforsecurity=False)
    for path in sorted(Path(__file__).parent.rglob("*.py")):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


_CODE = _code_version()
# {version: its caches}, on `sys` so that this version can free what the ones before it
# left in memory, even when their modules are gone.
_BY_VERSION: dict[str, list] = sys.__dict__.setdefault("_count_computed_caches", {})
for _old in [v for v in _BY_VERSION if v != _CODE]:
    for _cache in _BY_VERSION.pop(_old, []):
        _cache.clear()
_COMPUTED: list = []
_BY_VERSION[_CODE] = _COMPUTED


def computed_cache(**kwargs):
    """`st.cache_data(**kwargs)` for a value computed from downloaded data.

    Kept under the reading it was computed from, as well as the code: a page that was
    computing while new numbers took their place puts its result back after everything
    was cleared, and it would have been shown among the new ones for the whole day."""
    if "persist" not in kwargs:              # Streamlit ignores a TTL on those
        kwargs.setdefault("ttl", COMPUTED_TTL)

    def wrap(fn):
        fn.__qualname__ = f"{fn.__qualname__}@{_CODE}"      # part of Streamlit's cache key
        signature = inspect.signature(fn)

        def of_a_reading(reading, **arguments):
            return fn(**arguments)

        # The name without `functools.wraps`: Streamlit would take the arguments of *fn*
        # for this one's, and *reading* for the first of them.
        of_a_reading.__module__, of_a_reading.__qualname__ = fn.__module__, fn.__qualname__
        cached = st.cache_data(**kwargs)(of_a_reading)

        @functools.wraps(fn)
        def current(*args, **kw):
            bound = signature.bind(*args, **kw)
            bound.apply_defaults()           # f("x") and f("x", its default) are one entry
            return cached(stamp(), **bound.arguments)

        current.clear = cached.clear
        _COMPUTED.append(current)
        return current
    return wrap


def clear_computed() -> int:
    """Drop every computed cache this process has loaded; the downloads stay.
    Returns how many were cleared."""
    for cached in _COMPUTED:
        cached.clear()
    return len(_COMPUTED)


def roll_over_if_new_day() -> bool:
    """Ask for new numbers if the ones here were read on an earlier business day.

    With numbers of an earlier day in this process, they stay on the page and new ones
    are read beside them (`refresh`).  With none — a process just started — everything is
    cleared and the page loads: True when this call did the clearing.  Checked again
    under the lock: when several people open the dashboard in the morning, the first one
    clears and restamps, and the rest see today's stamp and leave the reload it started
    alone — a second clear would throw away a download in progress at a rate limit that
    makes every request count.
    """
    today = business_day(time.time())
    for scope in OWN_SOURCE:
        read = read_at(scope)
        if read is not None and business_day(read) != today:
            _forget_own_source(scope)
    if business_day(stamp()) == today:
        return False
    if any(is_ready(scope) for scope in TESTRAIL_SCOPES):
        from . import refresh  # lazy: it imports this module
        refresh.start()
        return False
    with _ROLLOVER_LOCK:
        if business_day(stamp()) == today:
            return False
        logger.warning("New business day %s: clearing yesterday's numbers", today)
        clear_everything()
        stamp()          # restamp now, so every other session sees today
        return True
