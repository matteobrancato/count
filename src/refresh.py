"""Read a new set of numbers while the one on the page stays there.

Until 2026-12-23 the first visit of the day, and every ↻, cleared the numbers and THEN
asked TestRail for new ones: at its 20 requests a minute that is a quarter of an hour of
loading box for everybody, with yesterday's numbers thrown away a moment before.  Now the
page goes on showing what it has, under its own date, and a thread reads the new set
beside it.  When the whole set is there it takes the place of the old one in one step:
the numbers on the page are always of one reading, never half and half, and a reading
that fails leaves them as they were.

The loading box is left for the one case with nothing to show: a process that has just
started.  One refresh at a time per process, whoever asked for it; its state lives on
`sys`, like the pacer's, so a deploy in the middle neither loses it nor starts a second.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from types import SimpleNamespace

from . import freshness
from . import testrail_client as tr
from .bu_rules import ALL_RULES

logger = logging.getLogger(__name__)

# After a failed reading, how long before a visit may start another; doubled each time.
RETRY_AFTER = 120.0
RETRY_MAX = 1800.0

_S = sys.__dict__.setdefault("_count_refresh_state", SimpleNamespace(
    lock=threading.Lock(), running=False, requests=0, expected=0, started=0.0,
    error="", failures=0, not_before=0.0))


def running() -> bool:
    return _S.running


def error() -> str:
    """Why the last reading failed; "" once one has succeeded."""
    return _S.error


def minutes_left() -> int | None:
    """About how long the running one still takes, from its own pace and the number of
    requests the last one needed; None until both are known."""
    done, since = _S.requests, time.time() - _S.started
    if not _S.running or not _S.expected or done < 10 or since < 30:
        return None
    return max(1, round((_S.expected - done) * since / done / 60))


def start() -> bool:
    """Read everything again in a thread; False when one is already reading, or when the
    last one failed a moment ago."""
    with _S.lock:
        if _S.running or time.time() < _S.not_before:
            return False
        _S.running, _S.requests, _S.started = True, 0, time.time()
    threading.Thread(target=_run, name="refresh", daemon=True).start()
    return True


def _run() -> None:
    started, served = _S.started, tr.requests_served()

    def count() -> None:
        _S.requests = tr.requests_served() - served

    try:
        payloads = tr.download_everything(
            sorted({r.suite_id for r in ALL_RULES}), on_request=count)
        # A deploy may have replaced this module while it was reading: the new code is
        # the one that has to compute the new numbers.
        current = sys.modules.get(__name__)
        getattr(current, "put_on_the_page", put_on_the_page)(payloads, started)
        _S.expected, _S.failures, _S.error = tr.requests_served() - served, 0, ""
        logger.warning("refresh: %d requests, new numbers in place after %.0fs",
                       _S.expected, time.time() - started)
    except Exception as exc:                          # the numbers on the page stay
        _S.failures += 1
        _S.error = str(exc)[:200] or type(exc).__name__
        _S.not_before = time.time() + min(RETRY_AFTER * 2 ** (_S.failures - 1), RETRY_MAX)
        logger.exception("refresh: failed, the numbers already there stay")
    finally:
        _S.running = False


def put_on_the_page(payloads: dict[tuple, bytes], read_at: float) -> None:
    """The one step in which the new set replaces the old: the caches are emptied, filled
    from *payloads* without a request, and what the page opens on is computed at once.
    A page asked for in these few seconds waits for them behind the loading box."""
    from .rules_engine import prebuild_in_background, warmup_cache
    tr.adopt(payloads, clear=lambda: freshness.clear_everything(read_at))
    for scope in freshness.TESTRAIL_SCOPES:
        warmup_cache(scope)
        freshness.mark_ready(scope)
    prebuild_in_background()
