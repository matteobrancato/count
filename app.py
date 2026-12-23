from __future__ import annotations

import logging
import sys
import threading
import time
import traceback
from contextlib import contextmanager

import streamlit as st

# After a deploy every open page runs again at once, and two things take modules away
# while they do: the guard, and Streamlit's own watcher.  A run caught half-way through
# its imports ended in "KeyError: 'src'" on the page of whoever had it open (seen at every
# deploy in the log, reported on 2026-12-22).  So one run imports at a time, and what the
# watcher took away is imported again.  The lock is on `sys`, which outlives the modules.
for _wait in (0.1, 0.2, 0.4, 0.8, 1.6, None):
    try:
        with sys.__dict__.setdefault("_count_import_lock", threading.RLock()):
            import deploy_guard

            # Before anything from src/: drop the modules imported from the previous
            # code, or the new app.py runs against them (see deploy_guard).
            deploy_guard.reload_after_deploy()

            from src import features, freshness, nextgen_bs, refresh
            from src import testrail_client as tr
            from src.methodology import METHODOLOGY_MD
            from src.ui import (
                backlog_tab,
                data_quality,
                global_filter,
                isolation,
                overview_tab,
                refresh_note,
                styles,
            )
            from src.ui.styles import COLORS
        break
    except (KeyError, AttributeError, ImportError):
        if _wait is None:
            raise                     # not a race: the code itself does not load
        sys.modules.pop("deploy_guard", None)
        time.sleep(_wait)

logger = logging.getLogger(__name__)


st.set_page_config(
    page_title="Automation Dashboard",
    page_icon="🧪",
    layout="wide",
    initial_sidebar_state="collapsed",
)


# -------------------------------------------------------------------- timings
# Where one run's time goes, section by section.  Module-level on purpose:
# Streamlit re-executes this script from scratch for every run, so the list
# starts empty each time and belongs to exactly one run — the same property
# that made a lock here useless makes this list correct.  Shown at the bottom
# of the page with ?debug=1; logged whenever a run is slow.
_TIMINGS: list[tuple[str, float]] = []
_SLOW_RUN_SECONDS = 5.0


@contextmanager
def _timed(label: str):
    t0 = time.perf_counter()
    try:
        yield
    finally:
        _TIMINGS.append((label, time.perf_counter() - t0))


def _report_timings(total: float) -> None:
    ranked = sorted(_TIMINGS, key=lambda item: -item[1])
    if total >= _SLOW_RUN_SECONDS:
        logger.warning("Slow run: %.1fs — %s", total,
                       ", ".join(f"{label} {secs:.2f}s" for label, secs in ranked[:6]))
    if st.query_params.get("debug") == "1":
        rows = "".join(f"| {label} | {secs:.3f} |\n" for label, secs in ranked)
        st.markdown(f"**Run timings** — {total:.2f}s total\n\n"
                    f"| section | seconds |\n|---|---:|\n{rows}")
        st.caption(nextgen_bs.setup_state())


# -------------------------------------------------------------------- header
# The icon and the title are ONE element, one inline-flex row that centres them on
# each other.  As two markdown elements they sat on two different line boxes —
# the icon a block, the title text in a <p> — and the title rode 8px below the
# icon's centre however the row was aligned.  A <span>, not a <div>: Streamlit
# gives a markdown block a -1rem bottom margin that the <p> around inline content
# is meant to pay back, and a bare block element does not.
_BRAND = (
    "<span style='display:inline-flex;align-items:center;gap:14px'>"
    f"<span style='flex:none;width:46px;height:46px;border-radius:13px;"
    f"display:inline-flex;align-items:center;justify-content:center;font-size:24px;"
    f"background:linear-gradient(135deg,{COLORS['brand']} 0%,{COLORS['brand_strong']} 100%);"
    f"box-shadow:0 3px 10px rgba(46,91,255,0.28)'>🧪</span>"
    "<span style='font-size:clamp(23px,6.4vw,30px);font-weight:700;line-height:1;white-space:nowrap;"
    "letter-spacing:-0.02em'>Automation Coverage</span></span>"
)


def _header() -> None:
    """The icon and the title, on one centred line."""
    st.markdown(_BRAND, unsafe_allow_html=True, width="content")


@st.dialog("🧭 Overview", width="large")
def _overview_dialog() -> None:
    """Cross-BU automated totals — a window, not a tab.  Its body runs only
    while it is open: as a tab it re-ran on every visit, and it answers a
    question people ask now and then, not the one they open the page for."""
    refresh_note.window_drawn()
    if not freshness.is_ready(global_filter.current()[0]):
        st.caption("Available once the data has finished loading.")
        return
    overview_tab.render()


def _utility_bar(scope: str):
    """The quiet line under the title:

        Data as of 21 Dec 2026, 09:05 CET ↻      How numbers are calculated · Data quality · Overview

    Returns the function that draws the part which needs the numbers.  On the run
    that loads them `main` calls it once the section is on screen: drawn before,
    it had nothing to report — and that is what stayed on the page.
    "Data quality" answered "available once the data has finished loading" to
    every first visit, with the numbers already in the table below it (seen
    live, 2026-12-21), because opening a popover does not rerun the page.

    The methodology needs no number, so it is there from the start: something to
    read while the first load of the day runs.
    """
    # Native horizontal flex rows (Streamlit ≥1.46): the items are centred on one
    # optical line by the framework, so no hand-rolled flex/line-height CSS is
    # needed — that was what left the labels sitting at different heights.
    row = {"horizontal": True, "vertical_alignment": "center", "gap": "small"}
    with st.container(key="freshness", horizontal_alignment="distribute", **row):
        data = st.container(key="freshness_data", width="content", **row)
        links = st.container(key="freshness_links", width="content", **row)
    with links, st.popover("ℹ️ How numbers are calculated"):
        # Marker class — see `:has(.methodology-panel)` in styles.py.
        st.markdown('<div class="methodology-panel"></div>', unsafe_allow_html=True)
        st.markdown(METHODOLOGY_MD)

    def finish() -> None:
        read_at = freshness.read_at(scope)
        ready = freshness.is_ready(scope)
        refresh_note.page_says(scope, read_at)
        with data:
            if read_at is not None:
                # A date, not "10h ago": these numbers get screenshotted, and an
                # age means nothing in a mail opened three days later.
                #
                # <span>, not <div>: Streamlit gives the markdown container a
                # margin-bottom of -1rem assuming a <p> inside supplies +1rem.  A
                # bare block <div> gets no such margin, so the box collapses 16px
                # and the text drifts below the row's centre line.
                st.markdown(
                    f"<span class='fresh-at' title='Read "
                    f"{freshness.relative_time(read_at)}'>Data as of "
                    f"<b>{freshness.as_of(read_at)}</b></span>",
                    unsafe_allow_html=True)
            # New numbers already on their way: say so, and nothing to press.  No help
            # tooltip on the ↻: it rendered a large card covering the label, and the
            # glyph + hover rotation are self-explanatory.
            coming = scope not in freshness.OWN_SOURCE and refresh_note.needed()
            if not (coming and refresh.running()) and st.button("↻", key="refresh_mini"):
                freshness.ask_for_new(scope)
                st.rerun()
            if coming and ready:
                refresh_note.render(read_at)
        # Each only where it has something to say: a control that could only answer
        # "not here" is clutter.
        with links:
            if data_quality.applies_to(scope):
                found = data_quality.finding_count(scope) if ready else None
                with st.popover("🧹 Data quality" + (f" · {found:,}" if found else "")):
                    if ready:
                        data_quality.render_body(scope)
                    else:
                        st.caption("Available once the data has finished loading.")
            # A button + dialog rather than a popover: a popover's body runs on
            # every rerun, open or not, and the Overview is not free to draw.
            if overview_tab.applies_to(scope) and st.button("🧭 Overview",
                                                            key="overview_open"):
                _overview_dialog()

    return finish


# -------------------------------------------------------------------- credentials gate
def _creds_ok() -> bool:
    try:
        tr.TestRailCredentials.from_secrets()
        return True
    except tr.TestRailError as exc:
        _header()          # the brand alone: there is nothing to count
        st.error(str(exc))
        st.code(
            '# .streamlit/secrets.toml\n'
            'TESTRAIL_URL = "https://elabaswatson.testrail.io"\n'
            'TESTRAIL_USER = "your.email@example.com"\n'
            'TESTRAIL_API_KEY = "your_api_key"',
            language="toml",
        )
        return False


def _render_isolated(render_fn, label: str, anim_key: str = "") -> None:
    """Run one section's renderer so that its failure stays in its own place
    (see `isolation`), and time it."""
    with _timed(label):
        isolation.render_isolated(render_fn, label, anim_key)


# -------------------------------------------------------------------- sections
# (tab label, renderer, animation container key).  One table instead of
# hand-written calls, so adding or reordering a tab is a one-line change.
#
# The page is the Backlog table.  Everything specific to ONE Business Unit is in
# the window a click on its row opens (`bu_popup`), so it is not a tab.  What would
# be a tab is what is not about one BU, and today that is Leakage alone, switched
# off (`features`): with a single section there is no tab bar to draw.
_SECTIONS = [("📋 Backlog", backlog_tab.render_page, "backlog_anim")]
if features.LEAKAGE:
    from src.ui import leakage_tab  # noqa: E402
    _SECTIONS.append(("🌍 Leakage · All BUs", leakage_tab.render_all_bus, ""))
_LABELS = [label for label, _fn, _anim in _SECTIONS]


def _warm_up(scope: str, cold: bool) -> None:
    """Make sure the data of *scope* is loaded, showing the loader if it is not.

    Warm: nothing at all.  Each section asks for the data it uses and gets a
    cache hit; calling the warm-up anyway cost 0.13-0.17 s on EVERY click,
    because st.cache_data hands back a copy (an unpickle) of the big frames on
    every hit — measured live, 45% of a Backlog rerun.
    Cold: a step-by-step status that lives in an
    st.empty slot and is REMOVED when done (a CSS-hidden box stayed in the DOM
    and replayed its animation on every tab switch), then a transient toast.
    A failure never blanks the tab — worst case each section fetches lazily
    and surfaces its own error.
    """
    if not cold:
        return
    from src.rules_engine import warmup_cache
    try:
        slot = st.empty()
        t0 = time.time()
        with _timed("Warm-up (loading)"), slot.container(), \
                st.container(key="warmup_status"), \
                st.status("⚡ Loading dashboard data…", expanded=True) as status:
            warmup_cache(
                scope, on_step=status.write,
                # `expanded=True` on EVERY label update.  Without it Streamlit
                # 1.59 re-sends the block with `expanded` cleared, and the
                # frontend reads that as closed: the first progress tick
                # collapsed the box, so the steps were written but never seen.
                # Verified against a real 1.59.2 server.
                on_label=lambda lbl: status.update(label=lbl, expanded=True),
            )
            status.update(label="✅ Dashboard ready", state="complete",
                          expanded=False)
        slot.empty()
        elapsed = time.time() - t0
        # Only when there was a load to speak of: a new visitor on data that is
        # already warm used to be told "Dashboard loaded in 0 sec."
        if elapsed >= 2:
            st.toast(f"Dashboard loaded in {elapsed:.0f} sec.", icon="✅")
        freshness.mark_ready(scope)
    except Exception:  # noqa: BLE001
        logger.exception("Warm-up failed")
        st.warning("⚠️ Part of the data pre-load failed — sections will load "
                   "lazily and may be slower on first view.")


# -------------------------------------------------------------------- main
def main() -> None:
    _t_main = time.perf_counter()
    refresh_note.page_drawn()
    with _timed("Styles"):
        # The global design system — purely cosmetic, must run first.
        styles.inject()
    if not _creds_ok():
        st.stop()

    # The first run of a new business day has new numbers read, beside yesterday's if
    # they are here; every other run of the day is a cache hit.  Decided before anything
    # is drawn, so the freshness bar and the loader agree on it.
    try:
        with _timed("Daily rollover check"):
            freshness.roll_over_if_new_day()
    except Exception:  # noqa: BLE001 — yesterday's numbers beat a blank page
        logger.exception("Daily rollover failed; serving the cached numbers")

    if features.AI_ASSISTANT:
        # Render the floating chat FIRST — Streamlit renders incrementally, so
        # placing it here makes the FAB appear immediately, before the (slow) data
        # fetches in the tab renders below.  `position: fixed` in the CSS handles
        # the visual placement, so DOM order doesn't matter.
        try:
            with _timed("Dexter button"):
                from src.ui import chat_assistant
                chat_assistant.render_floating_button()
        except Exception:  # noqa: BLE001 — never let the chat break the app
            logger.exception("Dexter's button failed to render")

    # NOTE on load UX: the page's chrome comes first (instant skeleton), then the
    # whole cache is warmed where the data will be, not in a blocking pre-fetch
    # before it, which used to leave the area blank.

    # ONE top bar — the brand on the left, the scope switch every tab reads on
    # the right.  Horizontal containers wrap, so a narrow window gets two tidy
    # rows, not an overflow.
    with st.container(key="topbar", horizontal=True, vertical_alignment="center",
                      horizontal_alignment="distribute", gap="medium"):
        with _timed("Header"):
            _header()
        with st.container(key="topbar_controls", horizontal=True, width="content",
                          vertical_alignment="center", gap="small"), \
                _timed("Global filter"):
            global_filter.render()

    scope, _ = global_filter.current()
    # Next Gen and Martech are read from elsewhere, in seconds: whoever opens one of
    # them in a process that has just started does not sit through TestRail's download.
    ready = freshness.is_ready(scope)
    cold = not ready and scope not in freshness.OWN_SOURCE
    with st.container() if ready else isolation.clean_area():
        _page(scope, ready, cold)

    # Pre-builds, only on the run that just loaded the data: once they are built
    # they serve every session, and even cache hits cost a little.
    if cold:
        _prebuild()

    _report_timings(time.perf_counter() - _t_main)


def _page(scope: str, ready: bool, cold: bool) -> None:
    """What is under the top bar: the utility bar and the section on screen.  *ready*:
    this process has the numbers of *scope*; *cold*: it has to load them from TestRail."""
    if len(_SECTIONS) > 1:
        # Wrap the tab bar in a relative-positioned zone so the utility bar can
        # be pinned to its top-right (= the tab row), reliably level with the tabs.
        with st.container(key="tabs_zone"), _timed("Utility bar + tab bar"):
            finish_bar = _utility_bar(scope)
            # LAZY tabs: only the selected one executes.  Streamlit otherwise runs
            # every tab body on every interaction — measured live on 2026-09-26,
            # 2.15 s per click with all caches warm, 87% of it in tabs nobody was
            # looking at.  Switching tab now costs a rerun of that one tab instead
            # of being free; every other click costs one tab instead of all of them.
            tabs = st.tabs(_LABELS, key="section", on_change="rerun")
        open_index = next((i for i, t in enumerate(tabs) if t.open), 0)
        body = tabs[open_index]
    else:
        # One section: a tab bar with one tab is a choice nobody can make.
        with _timed("Utility bar"):
            finish_bar = _utility_bar(scope)
        open_index, body = 0, st.container()

    # With the numbers there (every run but the one that loads them) the bar comes
    # first: left for last, it fades while a Business Unit's window is being drawn.
    if ready:
        finish_bar()

    label, render_fn, anim_key = _SECTIONS[open_index]
    try:
        with body:
            # The data every tab reads is warmed here, in whichever tab is on
            # screen, so the loader shows where the user is looking and the
            # page is never blank.  Data stays shared: switching tab renders,
            # it does not re-download.
            _warm_up(scope, cold)
            _render_isolated(render_fn, label, anim_key)
    except Exception as exc:  # noqa: BLE001 — global safety net, never crash the app
        isolation.rerun_if_overtaken()
        logger.exception("Unexpected failure in the %s tab", label)
        st.error(f"Unexpected error: {exc}")
        with st.expander("Traceback"):
            st.code(traceback.format_exc())
    if not ready:
        finish_bar()


def _prebuild() -> None:
    """Start the background pre-build — never waited on (see rules_engine)."""
    try:
        from src.rules_engine import prebuild_in_background
        with _timed("Pre-build started (background)"):
            prebuild_in_background()
    except Exception:  # noqa: BLE001 — each section builds its own on demand
        logger.exception("Could not start the background pre-build")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        isolation.rerun_if_overtaken()
        raise
