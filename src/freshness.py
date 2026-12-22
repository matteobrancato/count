"""When the dashboard's numbers go stale: once a day, at the first visit.

Asked for on 2026-09-26: load once, then keep it for the whole day, so every
visit after the first is instant.  So there is no timed refresh any more.  The
first run of each business day finds numbers stamped on an earlier day, clears
every cache and reloads from TestRail; every other run that day is a cache hit.
The ↻ in the freshness bar still forces a reload at any time.

Everything here lives in an IMPORTED module on purpose.  Streamlit re-executes
the main script from scratch on every rerun, so module-level state in app.py —
a lock, a flag — is recreated each time and shared by no one.  The old
refresh watchdog kept its "single-flight across sessions" lock there, and it
never protected anything.
"""
from __future__ import annotations

import hashlib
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

_ROLLOVER_LOCK = threading.Lock()


@st.cache_data(show_spinner=False, persist="disk")
def stamp() -> float:
    """Wall-clock time the current cached numbers were fetched.

    Persisted with the TestRail payloads it describes, so a restart cannot
    re-label day-old numbers "Updated just now".  No `ttl`: Streamlit ignores
    it on persisted caches (and logs a warning saying so on every boot).
    """
    return time.time()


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
# The stamp of the numbers this PROCESS has loaded and computed.  It used to be a
# flag of each session, so everybody's first visit went through the loader's path
# with the numbers already there, and the page drew itself as if they were not.  A
# module global is the right lifetime twice over: every session shares it, and it
# goes with the module when a deploy reloads `src/` — which is exactly when the
# computed numbers are dropped and the loader is needed again.
_ready_for: float | None = None


def is_ready() -> bool:
    """Whether the numbers of the current stamp are loaded in this process.  A
    clear (the daily rollover, or ↻ pressed by anyone) moves the stamp, and sends
    EVERY open session back through the visible loader."""
    return _ready_for is not None and _ready_for == stamp()


def mark_ready() -> None:
    global _ready_for
    _ready_for = stamp()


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


def clear_everything() -> None:
    """Forget every cached number, so the next run reloads from TestRail.

    `st.cache_data.clear()` rather than a list of caches.  The ↻ button and
    the old watchdog each kept a hand-written list, the two had drifted apart,
    and neither cleared the Production Sanity run or the tile downloads — after
    a refresh the tiles showed new counts while their CSV held the old rows.
    """
    from . import testrail_client as tr  # lazy: testrail_client imports DAY_TTL

    st.cache_data.clear()
    tr.reset_warm_state()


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
    """`st.cache_data(**kwargs)` for a value computed from downloaded data."""
    def wrap(fn):
        fn.__qualname__ = f"{fn.__qualname__}@{_CODE}"      # part of Streamlit's cache key
        cached = st.cache_data(**kwargs)(fn)
        _COMPUTED.append(cached)
        return cached
    return wrap


def clear_computed() -> int:
    """Drop every computed cache this process has loaded; the downloads stay.
    Returns how many were cleared."""
    for cached in _COMPUTED:
        cached.clear()
    return len(_COMPUTED)


def roll_over_if_new_day() -> bool:
    """Clear everything if the numbers were fetched on an earlier business day.

    Returns True when this call did the clearing.  Checked again under the
    lock: when several people open the dashboard in the morning, the first one
    clears and restamps, and the rest see today's stamp and leave the reload
    it started alone — a second clear would throw away a download in progress
    at a rate limit that makes every request count.
    """
    today = business_day(time.time())
    if business_day(stamp()) == today:
        return False
    with _ROLLOVER_LOCK:
        if business_day(stamp()) == today:
            return False
        logger.warning("New business day %s: clearing yesterday's numbers", today)
        clear_everything()
        stamp()          # restamp now, so every other session sees today
        return True
