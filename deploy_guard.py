"""Reload the dashboard's own modules after a deploy — app.py calls this first.

Streamlit re-reads app.py on every run but keeps the modules it has imported.
When Streamlit Cloud pulls a commit while no session is watching the files,
the new app.py runs against the OLD src/ modules.  On 2026-09-28 that first
showed stale text, then crashed the whole app (app.py asked backlog_tab for a
function the old module did not have) until someone rebooted it.

So on every run, before app.py imports anything from src/: if a source file under src/
is not the one the last run saw, every src module is dropped from sys.modules, once, and
the imports that follow load the deployed code.
The downloaded data survives (TestRail and Jira payloads, the stamp).  The numbers
computed from it do not: they are kept under the version of the code that computed them
(`src.freshness.computed_cache`), and the outgoing code is asked to clear its own first.
Module-level state starts afresh, as after a reboot — except the
TestRail pacer, which lives on `sys` (see `src/testrail_client.py`): a download
already running keeps its old module, and two pacers on one quota held the
2026-11-18 cold load at ~1 request a minute.

app.py calls `reload_after_deploy()` on every run, before its own imports from
src/, one run at a time.  This module stays outside src/ so that it is never among the
modules it drops.
"""
from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path

PACKAGE = "src"
# {source file: mtime} at the last run.  Kept on `sys`, which is never unloaded,
# because this module is itself loaded again when it changes.
_SEEN_ATTR = "_count_deploy_guard_files"


def _ours(name: str) -> bool:
    return name == PACKAGE or name.startswith(PACKAGE + ".")


def sources(root: Path | None = None) -> dict[str, float]:
    """{source file of the package: when it changed}, read from the disk and not from
    the loaded modules: Streamlit's own watcher may have dropped those already, and a
    module loaded later would then look like a second deploy."""
    root = Path(__file__).with_name(PACKAGE) if root is None else root
    found = {}
    for path in root.rglob("*.py"):
        try:
            found[str(path)] = path.stat().st_mtime
        except OSError:                       # replaced while being listed
            continue
    return found


def older_than_source(modules: Mapping) -> list[str]:
    """Names of loaded src modules whose source is newer than their bytecode: for the
    first run that looks, when there is no earlier one to compare with."""
    stale = []
    for name, mod in list(modules.items()):
        source, compiled = getattr(mod, "__file__", None), getattr(mod, "__cached__", None)
        if not _ours(name) or not source or not compiled:
            continue
        try:
            if os.path.getmtime(source) > os.path.getmtime(compiled):
                stale.append(name)
        except OSError:
            continue
    return stale


def clear_computed(modules: Mapping) -> int:
    """Have the loaded code drop the numbers it computed; returns how many
    caches it cleared (0 when that code has no such hook, as before
    2026-10-13).  A failure is logged, never raised: a deploy must load."""
    clear = getattr(modules.get(f"{PACKAGE}.freshness"), "clear_computed", None)
    if clear is None:
        return 0
    try:
        return int(clear())
    except Exception:
        logging.getLogger(__name__).exception("Clearing the computed caches failed")
        return 0


def reload_after_deploy() -> list[str]:
    """Drop every src module if any source changed; returns what changed."""
    now, seen = sources(), sys.__dict__.get(_SEEN_ATTR)
    changed = (older_than_source(sys.modules) if seen is None else
               sorted(Path(p).stem for p in now.keys() | seen.keys()
                      if now.get(p) != seen.get(p)))
    sys.__dict__[_SEEN_ATTR] = now
    if changed:
        clear_computed(sys.modules)
        for name in [n for n in list(sys.modules) if _ours(n)]:
            sys.modules.pop(name, None)
        logging.getLogger(__name__).warning(
            "Deploy detected (%s changed): reloading every src module", ", ".join(changed[:5]))
    return changed
