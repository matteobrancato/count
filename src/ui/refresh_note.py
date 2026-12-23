"""The words beside the date while new numbers are being read (see `src/refresh.py`).

The page keeps the numbers it has, so it has to say that others are coming, and to show
them when they are there without being asked.  This piece alone looks at the clock, and
only while there is something to wait for: the page has no timer of its own.
"""
from __future__ import annotations

import streamlit as st

from .. import freshness, refresh

_WINDOW = "_a_window_was_drawn"
_SHOWN = "_reading_on_the_page"


def page_drawn() -> None:
    """A new run of the page: no window is open until one is drawn."""
    st.session_state[_WINDOW] = False


def window_drawn() -> None:
    st.session_state[_WINDOW] = True


def page_says(scope: str, read_at: float | None) -> None:
    """The page has just written *read_at* as the date of its numbers."""
    st.session_state[_SHOWN] = (scope, read_at)


def page_is_behind(scope: str) -> bool:
    """Whether *scope* was read again after the page was drawn: a window opened on it
    would show the new numbers over the old ones."""
    drawn, shown = st.session_state.get(_SHOWN, (None, None))
    now = freshness.read_at(scope)
    return drawn == scope and None not in (shown, now) and shown != now


def _note(text: str) -> None:
    st.markdown(f"<span class='fresh-note'>{text}</span>", unsafe_allow_html=True)


def needed() -> bool:
    return refresh.running() or bool(refresh.error())


@st.fragment(run_every=5)
def render(shown: float) -> None:
    """*shown* is the stamp of the numbers on the page."""
    if refresh.running():
        left = refresh.minutes_left()
        _note("New numbers are being read from TestRail, "
              + (f"about {left} min left" if left else "it takes about 15 minutes"))
    elif freshness.stamp() != shown:
        # Drawing the page again closes the window somebody may be reading in: then it is
        # for them to say when.
        if not st.session_state.get(_WINDOW):
            st.rerun(scope="app")
        if st.button("New numbers are ready: show them", key="show_new_numbers"):
            st.rerun(scope="app")
    elif refresh.error():
        # The reason stays in the log: a connection error carries the server's address, and
        # this page is public.
        _note("TestRail could not be read again: these are the last numbers")
