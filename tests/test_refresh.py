"""New numbers are read beside the ones on the page, and replace them in one step."""
from __future__ import annotations

import pickle
import threading
import time
import types

import pytest

from src import freshness, refresh
from src import testrail_client as tr
from src.ui import refresh_note

DAY = 86400.0


@pytest.fixture
def state(monkeypatch):
    """The refresh at rest, and what it calls replaced by the test's own."""
    s = types.SimpleNamespace(lock=threading.Lock(), running=False, requests=0, expected=0,
                              started=0.0, error="", failures=0, not_before=0.0)
    monkeypatch.setattr(refresh, "_S", s)
    return s


def _wait(state) -> None:
    limit = time.time() + 5
    while state.running and time.time() < limit:
        time.sleep(0.01)
    assert not state.running


class Client:
    """TestRail with one suite of two cases in project 7."""
    def __init__(self, title="new", broken=""):
        self.title, self.broken, self.asked = title, broken, []

    def _say(self, what, value):
        self.asked.append(what)
        if what == self.broken:
            raise tr.TestRailError(f"{what} refused")
        return value

    def get_case_fields(self): return self._say("fields", [{"id": 1}])
    def get_case_types(self): return self._say("types", [{"id": 2}])
    def get_priorities(self): return self._say("priorities", [{"id": 3}])
    def get_suite(self, sid): return self._say("suite", {"id": sid, "project_id": 7})
    def get_sections(self, pid, sid): return self._say("sections", [{"id": 4}])
    def get_labels(self, pid): return self._say("labels", [{"id": 5, "title": "big"}])

    def get_cases(self, pid, sid):
        return self._say("cases", [{"id": 1, "title": self.title, "custom_steps": "long"},
                                   {"id": 2, "title": self.title}])


@pytest.fixture
def testrail(monkeypatch):
    """`install(client)`, on caches that are empty before and after."""
    caches = (tr.fetch_case_fields, tr.fetch_case_types, tr.fetch_priorities, tr.fetch_suite,
              tr._fetch_sections_cached, tr._fetch_cases_cached, tr._fetch_labels_cached)

    def install(client):
        monkeypatch.setattr(tr, "_get_client", lambda: client)
        return client

    monkeypatch.setattr(tr, "_start_probe_window", lambda: None)
    for cache in caches:
        cache.clear()
    yield install
    for cache in caches:
        cache.clear()


class TestReadingBeside:
    def test_the_numbers_on_the_page_are_not_touched_while_new_ones_are_read(self, testrail):
        testrail(Client("old"))
        assert tr.fetch_cases(7, 1)[0]["title"] == "old"
        testrail(Client("new"))
        got = tr.download_everything([1])
        assert tr.fetch_cases(7, 1)[0]["title"] == "old"
        assert pickle.loads(got["cases", 7, 1])[0] == {"id": 1, "title": "new"}   # slimmed too

    def test_one_payload_missing_is_no_new_set(self, testrail):
        """Half today and half yesterday is a set of numbers of no day."""
        testrail(Client(broken="sections"))
        with pytest.raises(tr.TestRailError):
            tr.download_everything([1])

    def test_the_new_set_becomes_the_cached_one_without_a_request(self, testrail):
        testrail(Client("new"))
        got = tr.download_everything([1])
        asked = testrail(Client("never asked")).asked
        tr.adopt(got)
        assert tr.fetch_cases(7, 1)[0]["title"] == "new"
        assert tr.fetch_labels(7) == {5: "big"} and tr.resolve_project_id(1) == 7
        assert tr.fetch_case_fields() and tr.fetch_sections(7, 1)
        assert asked == [] and tr._S.staged == {}

    def test_nobody_asks_testrail_while_the_caches_are_empty(self, testrail):
        testrail(Client("new"))
        got, seen = tr.download_everything([1]), []
        asked = testrail(Client("never asked")).asked

        def clear():
            tr._fetch_cases_cached.clear()
            seen.append(tr.fetch_cases(7, 1)[0]["title"])            # a page, meanwhile
        tr.adopt(got, clear=clear)
        assert seen == ["new"] and asked == []

    def test_every_payload_the_dashboard_reads_is_in_the_set(self, testrail):
        """A reader left out would be asked of TestRail by whoever opens the page."""
        testrail(Client())
        assert {k[0] for k in tr.download_everything([1])} == set(tr._READERS)


class TestStart:
    def test_one_at_a_time(self, state, monkeypatch):
        go, runs = threading.Event(), []
        monkeypatch.setattr(tr, "download_everything",
                            lambda *_a, **_k: runs.append(1) or go.wait(5) and {})
        monkeypatch.setattr(refresh, "put_on_the_page", lambda *_a: None)
        assert refresh.start() is True
        assert refresh.running() and refresh.start() is False
        go.set()
        _wait(state)
        assert runs == [1]

    def test_a_failure_leaves_the_numbers_and_waits_before_the_next_try(self, state, monkeypatch):
        placed = []
        monkeypatch.setattr(refresh, "put_on_the_page", lambda *a: placed.append(a))

        def refused(*_a, **_k):
            raise tr.TestRailError("503")
        monkeypatch.setattr(tr, "download_everything", refused)
        assert refresh.start() is True
        _wait(state)
        assert placed == [] and refresh.error() == "503"
        assert refresh.start() is False                       # not at every click
        assert state.not_before - time.time() == pytest.approx(refresh.RETRY_AFTER, abs=5)
        state.not_before = 0.0
        monkeypatch.setattr(tr, "download_everything", lambda *_a, **_k: {("x",): b""})
        assert refresh.start() is True
        _wait(state)
        assert len(placed) == 1 and refresh.error() == "" and state.failures == 0

    def test_after_a_deploy_the_new_code_computes_the_new_numbers(self, state, monkeypatch):
        placed = []
        monkeypatch.setattr(tr, "download_everything", lambda *_a, **_k: {})
        monkeypatch.setitem(refresh.sys.modules, "src.refresh", types.SimpleNamespace(
            put_on_the_page=lambda *_a: placed.append("new code")))
        monkeypatch.setattr(refresh, "put_on_the_page", lambda *_a: placed.append("old code"))
        refresh.start()
        _wait(state)
        assert placed == ["new code"]

    def test_the_time_left_follows_the_pace_of_this_reading(self, state):
        assert refresh.minutes_left() is None
        state.running, state.started = True, time.time() - 300
        state.requests, state.expected = 100, 0
        assert refresh.minutes_left() is None                 # the first one: not known
        state.expected = 300
        assert refresh.minutes_left() == 10


class TestWhoAsksForNewNumbers:
    @pytest.fixture
    def seen(self, monkeypatch):
        did = []
        monkeypatch.setattr(refresh, "start", lambda: did.append("read beside") or True)
        monkeypatch.setattr(freshness, "clear_everything", lambda *_a: did.append("cleared"))
        monkeypatch.setattr(freshness, "_own_reads", {})
        return did

    def test_yesterdays_numbers_stay_while_todays_are_read(self, seen, monkeypatch):
        old = time.time() - 2 * DAY
        monkeypatch.setattr(freshness, "stamp", lambda: old)
        monkeypatch.setattr(freshness, "_ready_for", {"mobile_app": old})   # any will do
        assert freshness.roll_over_if_new_day() is False
        assert seen == ["read beside"] and freshness.is_ready("mobile_app")

    def test_a_process_with_nothing_to_show_loads_as_before(self, seen, monkeypatch):
        stamps = [time.time() - 2 * DAY]
        monkeypatch.setattr(freshness, "stamp", lambda: stamps[0])
        monkeypatch.setattr(freshness, "_ready_for", {})
        assert freshness.roll_over_if_new_day() is True
        assert seen == ["cleared"]

    def test_the_arrow_reads_again_only_what_is_on_the_page(self, seen, monkeypatch):
        """Pressed on Next Gen it used to clear the Website too, and the next visitor
        there sat through the whole download."""
        from src import martech, nextgen_bs
        for name, source in (("next_gen", nextgen_bs), ("martech", martech)):
            monkeypatch.setattr(source, "forget", lambda name=name: seen.append(name))
            freshness.note_read(name, time.time())
        monkeypatch.setattr(freshness, "is_ready", lambda _scope: True)
        freshness.ask_for_new("next_gen")
        assert seen == ["next_gen"] and freshness.read_at("next_gen") is None
        freshness.ask_for_new("martech")
        freshness.ask_for_new("website")
        assert seen == ["next_gen", "martech", "read beside"]

    def test_a_source_of_its_own_is_read_again_on_a_new_day(self, seen, monkeypatch):
        from src import nextgen_bs
        monkeypatch.setattr(nextgen_bs, "forget", lambda: seen.append("next_gen"))
        monkeypatch.setattr(freshness, "stamp", time.time)
        freshness.note_read("next_gen", time.time() - 2 * DAY)
        freshness.note_read("martech", time.time())
        freshness.roll_over_if_new_day()
        assert seen == ["next_gen"]
        assert freshness.read_at("martech") is not None

    def test_the_new_numbers_are_of_when_their_reading_began(self, monkeypatch):
        monkeypatch.setattr(freshness.st.cache_data, "clear", freshness.stamp.clear)
        monkeypatch.setattr(tr, "reset_warm_state", lambda: None)
        freshness.clear_everything(1_797_840_000.0)
        assert freshness.stamp() == 1_797_840_000.0
        freshness.stamp.clear()
        assert freshness.stamp() == pytest.approx(time.time(), abs=5)


class TestAComputedNumberBelongsToAReading:
    def test_what_an_old_run_puts_back_is_not_read_again(self, monkeypatch):
        """A page computing during the swap stores its result after everything was
        cleared: under the old reading, where nobody looks for it."""
        reading, source = [1.0], ["old"]
        monkeypatch.setattr(freshness, "stamp", lambda: reading[0])
        monkeypatch.setattr(freshness, "_COMPUTED", [])

        @freshness.computed_cache(show_spinner=False)
        def number(scope, run="all"):
            """doc"""
            was = source[0]
            if was == "old" and scope == "slow":              # the swap, in the middle of it
                source[0], reading[0] = "new", 2.0
                number.clear()
            return f"{was} {scope} {run}"

        assert number("slow") == "old slow all"
        assert number("slow") == "new slow all"
        assert number.__wrapped__("x") == "new x all" and number.__doc__ == "doc"

    def test_an_argument_left_out_is_the_same_entry_as_its_default(self, monkeypatch):
        monkeypatch.setattr(freshness, "stamp", lambda: 1.0)
        monkeypatch.setattr(freshness, "_COMPUTED", [])
        runs = []

        @freshness.computed_cache(show_spinner=False)
        def counted(scope, run="all"):
            runs.append((scope, run))
            return len(runs)

        assert counted("a") == counted("a", "all") == counted(scope="a", run="all") == 1
        assert counted("a", "smoke") == 2 and counted("b") == 3


def _page():
    """A page with the note alone, on numbers stamped 1.0."""
    import streamlit as st

    from src.ui import refresh_note
    refresh_note.page_drawn()
    if st.session_state.get("window"):
        refresh_note.window_drawn()
    st.session_state["runs"] = st.session_state.get("runs", 0) + 1
    if refresh_note.needed():
        refresh_note.render(1.0)


class TestAPageLeftOpen:
    @pytest.mark.parametrize("drawn, shown, now, behind", [
        ("website", 1.0, 2.0, True), ("website", 1.0, 1.0, False),
        ("next_gen", 1.0, 2.0, False), ("website", None, 2.0, False),
        ("website", 1.0, None, False)])
    def test_its_window_does_not_show_new_numbers_over_old_ones(
            self, monkeypatch, drawn, shown, now, behind):
        monkeypatch.setattr(refresh_note.st, "session_state", {})
        monkeypatch.setattr(freshness, "read_at", lambda _s: now)
        assert not refresh_note.page_is_behind("website")            # nothing drawn yet
        refresh_note.page_says(drawn, shown)
        assert refresh_note.page_is_behind("website") is behind


class TestWhatThePageSays:
    @pytest.fixture
    def page(self, state, monkeypatch):
        from streamlit.testing.v1 import AppTest
        monkeypatch.setattr(freshness, "stamp", lambda: 1.0)
        return AppTest.from_function(_page)

    def test_nothing_while_nothing_is_read(self, page):
        assert not page.run().markdown

    def test_new_numbers_are_coming(self, page, state):
        state.running = True
        assert "are being read from TestRail" in page.run().markdown[0].value

    def test_a_failure_is_said_and_its_reason_kept_for_the_log(self, page, state):
        """The page is public, and a connection error carries the server's address."""
        state.error = "HTTPSConnectionPool(host='testrail.example', port=443): timed out"
        text = page.run().markdown[0].value
        assert "these are the last numbers" in text and "testrail.example" not in text

    def test_a_window_somebody_reads_is_not_closed(self, page, state, monkeypatch):
        """Ready while a window is open: a button, and the page is left alone."""
        state.error = "earlier"                               # the note is on the page
        monkeypatch.setattr(freshness, "stamp", lambda: 2.0)
        page.session_state["window"] = True
        page.run()
        assert [b.label for b in page.button] == ["New numbers are ready: show them"]
        assert page.session_state["runs"] == 1

    def test_the_page_has_no_timer_of_its_own(self):
        """Only this piece looks at the clock, and it is drawn only when needed."""
        import inspect
        import pathlib
        timers = [p.name for p in [pathlib.Path("app.py"), *pathlib.Path("src").rglob("*.py")]
                  if "run_every" in p.read_text(encoding="utf-8")]
        assert timers == ["refresh_note.py"]
        assert "refresh_note.needed()" in inspect.cleandoc(
            pathlib.Path("app.py").read_text(encoding="utf-8"))
        assert refresh_note.needed() in (True, False)
