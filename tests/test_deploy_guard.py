"""The deploy guard: after a deploy, app.py must not run against old modules.

On 2026-09-28 Streamlit Cloud ran the new app.py with the src/ modules it had
imported before the pull, and the whole app crashed on a function the old
backlog_tab did not have.  On 2026-12-22 the pages that were open during a push showed
"KeyError: 'src'": several runs were dropping and importing the modules at once.
"""
from __future__ import annotations

import contextlib
import os
import pathlib
import subprocess
import sys
import types

import pytest

import deploy_guard as dg


def _module(tmp_path, name, source_age, bytecode_age):
    src = tmp_path / f"{name}.py"
    src.write_text("x = 1\n", encoding="utf-8")
    pyc = tmp_path / f"{name}.pyc"
    pyc.write_bytes(b"")
    now = 1_800_000_000
    os.utime(src, (now - source_age, now - source_age))
    os.utime(pyc, (now - bytecode_age, now - bytecode_age))
    mod = types.ModuleType(name)
    mod.__file__, mod.__cached__ = str(src), str(pyc)
    return mod


def test_at_first_sight_a_source_newer_than_its_bytecode_is_stale(tmp_path):
    modules = {"src.ui.backlog_tab": _module(tmp_path, "a", source_age=10, bytecode_age=100),
               "src.leakage": _module(tmp_path, "b", source_age=100, bytecode_age=10),
               "streamlit.x": _module(tmp_path, "c", source_age=10, bytecode_age=100)}
    assert dg.older_than_source(modules) == ["src.ui.backlog_tab"]


@pytest.fixture
def deployed(tmp_path, monkeypatch):
    """The guard on a package of its own, loaded once; the real src is not touched."""
    root = tmp_path / "pkg"
    (root / "ui").mkdir(parents=True)
    for name in ("__init__.py", "a.py", "ui/b.py"):
        (root / name).write_text("", encoding="utf-8")
    real = dg.sources
    loaded = {"src": 1, "src.a": 2, "streamlit": 3}
    monkeypatch.setattr(dg, "sources", lambda: real(root))
    monkeypatch.setattr(dg, "sys", types.SimpleNamespace(modules=loaded))
    assert dg.reload_after_deploy() == []                     # the first run
    return root, loaded


def _touch(path):
    later = path.stat().st_mtime + 60
    os.utime(path, (later, later))


def test_a_changed_file_drops_our_modules_once(deployed):
    root, loaded = deployed
    _touch(root / "a.py")
    assert dg.reload_after_deploy() == ["a"] and loaded == {"streamlit": 3}
    loaded["src"] = 4
    assert dg.reload_after_deploy() == [] and loaded["src"] == 4


def test_a_module_streamlit_already_dropped_is_still_a_deploy(deployed):
    """Its own watcher evicts what changed before the guard looks, and a module loaded
    later used to look like one more deploy: four reloads for one push (2026-12-22)."""
    root, loaded = deployed
    _touch(root / "ui" / "b.py")                              # not among the loaded ones
    assert dg.reload_after_deploy() == ["b"] and loaded == {"streamlit": 3}
    loaded["src.ui.b"] = 5
    assert dg.reload_after_deploy() == []


def test_a_file_added_or_removed_is_a_deploy(deployed):
    root, _loaded = deployed
    (root / "new.py").write_text("", encoding="utf-8")
    assert dg.reload_after_deploy() == ["new"]
    (root / "new.py").unlink()
    assert dg.reload_after_deploy() == ["new"]


# ── the imports of app.py ─────────────────────────────────────────────────────
def _import_block() -> str:
    """The first lines of app.py, up to the loop that imports src and its end."""
    text = pathlib.Path("app.py").read_text(encoding="utf-8")
    return text[:text.index("logger = logging.getLogger")]


def test_app_runs_the_guard_before_anything_from_src():
    lines = _import_block().splitlines()
    guard = next(i for i, ln in enumerate(lines) if "deploy_guard.reload_after_deploy()" in ln)
    first_src = next(i for i, ln in enumerate(lines) if ln.strip().startswith("from src"))
    assert guard < first_src


def _fresh_python(code: str) -> str:
    """Run *code* in an interpreter of its own: it empties sys.modules."""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
                          timeout=100)
    assert done.returncode == 0, done.stderr[-1500:]
    return done.stdout


def test_pages_open_during_a_deploy_do_not_fail():
    """Five pages run app.py's imports while another thread keeps taking the modules
    away, as Streamlit's watcher does in each session."""
    out = _fresh_python(f"""
import logging, sys, threading, time, traceback
logging.disable(logging.CRITICAL)
block = compile({_import_block()!r}, "app.py", "exec")
stop, failed, done = threading.Event(), [], []
def evict():
    for _ in range(12):
        time.sleep(0.15)
        for name in [n for n in list(sys.modules) if n.split(".")[0] in ("src", "deploy_guard")]:
            sys.modules.pop(name, None)
def page():
    while not stop.is_set():
        scope = {{"__name__": "page"}}
        try:
            exec(block, scope)
            assert scope["backlog_tab"].render_page and scope["COLORS"]
            done.append(1)
        except BaseException:
            failed.append(traceback.format_exc()[-300:])
        time.sleep(0.02)
threads = [threading.Thread(target=page) for _ in range(5)]
[t.start() for t in threads]
evict(); stop.set(); [t.join() for t in threads]
print(len(done) >= 5, failed[:2])
""")
    assert out.strip().endswith("True []"), out


def test_code_that_does_not_load_is_still_an_error():
    out = _fresh_python(f"""
import sys, time, types
time.sleep = lambda s: None
sys.modules["src"] = types.ModuleType("src")          # a package without our modules
sys.modules["deploy_guard"] = types.SimpleNamespace(reload_after_deploy=lambda: [])
import importlib.abc
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.startswith("deploy_guard"): raise ImportError("broken")
sys.meta_path.insert(0, Block())
try:
    exec({_import_block()!r}, {{"__name__": "page"}})
    print("loaded")
except ImportError:
    print("raised")
""")
    assert out.strip() == "raised"


def test_a_run_a_deploy_overtook_starts_again(monkeypatch):
    from src.ui import isolation
    again, shown = [], []
    monkeypatch.setattr(isolation, "st", types.SimpleNamespace(
        session_state={}, rerun=lambda: again.append(1), error=shown.append, code=shown.append,
        expander=lambda _l: contextlib.nullcontext()))

    def fails():
        raise ValueError("two versions at once")
    isolation.render_isolated(fails, "Backlog")
    assert not again and "two versions at once" in shown[0]       # an error of its own: shown
    monkeypatch.setitem(sys.modules, isolation.__name__, types.ModuleType("the new code"))
    isolation.render_isolated(fails, "Backlog")
    assert again == [1]
    isolation.render_isolated(fails, "Backlog")                   # still failing: no loop
    assert again == [1] and "two versions at once" in shown[-2]


# ── computed caches: cleared on a deploy, downloads kept (2026-10-13) ────────
def test_a_deploy_asks_the_outgoing_code_to_drop_its_computed_numbers():
    calls = []
    fresh = types.SimpleNamespace(clear_computed=lambda: calls.append(1) or 17)
    assert dg.clear_computed({"src.freshness": fresh}) == 17
    assert calls == [1]


def test_old_code_without_the_hook_or_a_failing_hook_never_blocks_a_deploy():
    assert dg.clear_computed({}) == 0
    assert dg.clear_computed({"src.freshness": types.SimpleNamespace()}) == 0

    def boom():
        raise RuntimeError("cache backend down")
    assert dg.clear_computed({"src.freshness": types.SimpleNamespace(clear_computed=boom)}) == 0


def test_every_cache_is_either_downloaded_data_or_a_computed_number():
    """A cache added under plain @st.cache_data is downloaded data and survives
    a deploy; anything computed must use `computed_cache`, or new logic would
    be served old numbers until the next full reload."""
    import re
    downloaded = {"_fetch_cases_cached", "_fetch_labels_cached", "_fetch_sections_cached",
                  "fetch_case_fields", "fetch_case_types", "fetch_priorities", "fetch_suite",
                  "_site_fields", "project_versions", "uat_issues", "incidents",
                  "_jira_issues", "stamp",
                  # Martech: one plan read from the second TestRail instance
                  "fetch_statuses", "_fetch_plan", "fetch_run_tests",
                  # Next Gen: the project read from BrowserStack
                  "_fetch_raw", "_fetch_folders"}
    found = set()
    for path in pathlib.Path("src").rglob("*.py"):
        found |= set(re.findall(r"@st\.cache_data\([^\n]*\)\ndef (\w+)",
                                path.read_text(encoding="utf-8")))
    assert found == downloaded


def test_a_computed_number_belongs_to_the_code_that_computed_it():
    """A run of the old code can finish after the deploy and store its result: under a
    key of its own, the new code never reads it."""
    from src import freshness
    from src.ui import data_quality
    assert data_quality._scan_testrail.__wrapped__.__qualname__ == f"_scan_testrail@{freshness._CODE}"


def test_what_another_version_left_in_memory_is_freed(monkeypatch):
    import importlib.util

    from src import freshness
    cleared = []
    old = types.SimpleNamespace(clear=lambda: cleared.append(1))
    monkeypatch.setattr(sys, "_count_computed_caches", {"0ld": [old, old]}, raising=False)
    spec = importlib.util.spec_from_file_location("src._freshness_again", freshness.__file__)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert cleared == [1, 1] and set(sys._count_computed_caches) == {freshness._CODE}


def test_clear_computed_clears_what_was_registered(monkeypatch):
    from src import freshness
    cleared = []
    fake = types.SimpleNamespace(clear=lambda: cleared.append(1))
    monkeypatch.setattr(freshness, "_COMPUTED", [fake, fake])
    assert freshness.clear_computed() == 2 and cleared == [1, 1]


class TestOnePacerAcrossADeploy:
    """A deploy re-imports src/, but a download already running keeps the module
    it started with.  On 2026-11-18 that left two pacers on one TestRail quota,
    each blind to the other's 429s, and the cold load crawled at ~1 request a
    minute.  Both versions of the client must pace on the SAME state."""

    @staticmethod
    def _second_copy(monkeypatch):
        """The client as a deploy re-imports it: a fresh module object."""
        import importlib.util
        import sys
        from pathlib import Path

        import src
        name = "src._testrail_client_after_deploy"
        path = Path(src.__file__).parent / "testrail_client.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)   # dataclasses look it up
        spec.loader.exec_module(module)
        return module

    def test_the_new_module_sees_the_old_one_s_cooldown_and_cap(self, monkeypatch):
        from src import testrail_client as old
        monkeypatch.setattr(old._S, "cooldown_until", 0.0)
        monkeypatch.setattr(old._S, "limit_observed", None)
        monkeypatch.setattr(old._S, "requests_served", old._S.requests_served)
        new = self._second_copy(monkeypatch)
        assert new._S is old._S
        old._learn_limit("API Rate Limit Exceeded - 20 per minute maximum allowed.")
        old._pace_cooldown(30)
        assert new._effective_limit() == 20          # one cap, learned once
        assert new.cooldown_remaining() > 25          # one pause for everybody
        assert new._sf_lock(("cases", 1, 2)) is old._sf_lock(("cases", 1, 2))

    def test_a_state_left_by_an_older_version_gains_the_new_fields(self, monkeypatch):
        import sys
        from types import SimpleNamespace

        from src import testrail_client as trc
        monkeypatch.setitem(sys.__dict__, trc._STATE_ATTR,
                            SimpleNamespace(pace_next=123.0))
        state = trc._shared_state()
        assert state.pace_next == 123.0               # kept, never reset
        assert state.limit_observed is None and state.sf_locks == {}
