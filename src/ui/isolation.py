"""Run one section's renderer so that its failure stays in its own place.

Shared by the main tabs and the Business Unit window: each
used to need its own try/except, or a single failing section blanked everything
drawn after it.  Here the section catches its own failure, logs it with the
traceback and shows it where it happened — the rest of the page stays usable.
"""
from __future__ import annotations

import logging
import sys
import traceback

import streamlit as st

logger = logging.getLogger(__name__)


def rerun_if_overtaken() -> None:
    """Start the run again if a deploy replaced this code while it was running.

    Such a run mixes two versions and can fail in ways neither would ("Can't pickle …:
    it's not the same object", in the log of December 2026).  Its error is about nothing
    the reader can act on, and used to stay on the page until they reloaded it.
    Once per replacement: an error that is still there after that is shown."""
    loaded = sys.modules.get(__name__)
    if loaded is not None and loaded.__dict__ is globals():
        return
    if st.session_state.get("_overtaken_by") != id(loaded):
        st.session_state["_overtaken_by"] = id(loaded)
        logger.warning("A deploy overtook this run: starting it again")
        st.rerun()


def render_isolated(render_fn, label: str, anim_key: str = "") -> None:
    """Call *render_fn*; an exception becomes an error box, not a blank page.

    *anim_key* wraps the section in a keyed container, the hook the fade-in
    animation in `styles.py` hangs on.  Streamlit's own control-flow exceptions
    (st.rerun, st.stop) are not `Exception`s and pass through untouched.
    """
    try:
        if anim_key:
            with st.container(key=anim_key):
                render_fn()
        else:
            render_fn()
    except Exception as exc:  # isolate, never cascade
        rerun_if_overtaken()
        logger.exception("%s failed to render", label)
        st.error(f"⚠️ {label} could not be rendered: {exc}")
        with st.expander("Technical details"):
            st.code(traceback.format_exc())
