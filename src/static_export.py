"""A static snapshot of Automation Coverage: one self-contained index.html.

    .venv\\Scripts\\python -m src.static_export

Reads TestRail ONCE, through the functions the app itself uses
(`rules_engine.evaluate_rules` behind `backlog_tab`'s run loaders, and
`backlog_tab._stats` for every figure), and writes
``exports/<YYYY-MM-DD>/index.html``: HTML, CSS and JavaScript inline, every
number in one ``const DATA = {...}`` block at the top of the script.  The page
only looks figures up — no count, ratio or threshold is computed in it — so it
cannot disagree with the app it was taken from.

What goes into the file is counts and the names of Business Units, countries
and devices: no case ids, no links, no people, no credentials.  Before the file
is written its text is checked for the TestRail host, any URL and the
credentials themselves (`_leaks`), and nothing is written if one is found.

Runs outside Streamlit: the app's caches fall back to memory, so every export
reads TestRail afresh and leaves nothing on disk but the page.  The TestRail
keys are the ones `streamlit run app.py` reads, `.streamlit/secrets.toml`.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import nextgen_bs
from . import testrail_client as tr
from .bu_rules import ALL_RULES
from .ui import backlog_tab as bl
from .ui.styles import COLORS, coverage_health, health_ink

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = Path(__file__).with_name("static_export.html")

# The scopes the app's switch offers that are counted from the TestRail
# baseline, in the switch's order.  Not here: Martech (one plan on another
# TestRail instance, no baseline).
SCOPES = ("website", "mobile_app", "next_gen")

# What `_stats` returns that the page shows, in the order each packed list
# carries it.  Percentages are rounded the way the app prints them (`:.1f`).
FIELDS = (
    "total", "u_total", "automated", "u_auto", "backlog", "u_back",
    "in_progress", "u_ip", "partially_automated", "u_part",
    "to_be_updated", "u_tbu", "not_applicable", "u_na", "unknown",
    "java", "testim", "playwright", "ios", "android",
    "cov_total", "cov_automatable", "cov_ex_partial", "na_pct",
)
_PERCENT = {"cov_total", "cov_automatable", "cov_ex_partial", "na_pct"}

# Device order in the selector; anything else follows alphabetically.
_DEVICE_ORDER = ("Desktop", "Mobile", "iOS", "Android")

# The DATA placeholder in the template, and the CSS-variables one.
_DATA_SLOT = "/*__DATA__*/null"
_CSS_SLOT = "/*__CSS_VARS__*/"

logger = logging.getLogger(__name__)


class ExportError(RuntimeError):
    """The export cannot produce an honest page; nothing is written."""


# ── figures ────────────────────────────────────────────────────────────────────
def _pack(s: dict) -> list:
    """`_stats` output as a list in FIELDS order."""
    return [float(f"{s[f]:.1f}") if f in _PERCENT else int(s[f]) for f in FIELDS]


def _ordered_devices(values) -> list[str]:
    known = [d for d in _DEVICE_ORDER if d in values]
    return known + sorted(d for d in values if d not in _DEVICE_ORDER)


def _cells(expanded: pd.DataFrame, auto: pd.DataFrame) -> tuple[list, list, dict]:
    """Every (country, device) slice of a BU's baseline rows, through `_stats`.

    "" stands for "all".  A slice with no rows is left out, so the page can say
    so instead of showing a row of zeros.
    """
    country = expanded["country_label"].astype("string").fillna("")
    device = expanded["device"].astype("string").fillna("")
    countries = sorted({c for c in country if c},
                       key=lambda c: bl.COUNTRY_NAMES.get(c, c))
    devices = _ordered_devices({d for d in device if d})
    cells: dict[str, list] = {}
    for c in ["", *countries]:
        for d in ["", *devices]:
            mask = pd.Series(True, index=expanded.index)
            if c:
                mask &= country.eq(c)
            if d:
                mask &= device.eq(d)
            sub = expanded[mask]
            if not sub.empty:
                cells[f"{c}|{d}"] = _pack(bl._stats(sub, auto))
    return ([[c, bl.COUNTRY_NAMES.get(c, c)] for c in countries], devices, cells)


def _backlog_share(backlog: int, total: int) -> tuple[float, str] | None:
    """The table's Backlog health figure (`backlog_tab._backlog_pct_html`):
    the backlog's share of the Total, green up to the agreed threshold."""
    if not total:
        return None
    pct, over = bl._backlog_health(backlog, total)
    return pct, health_ink(COLORS["danger"] if over else COLORS["success"])


def _run_entry(run: str, scope: str, by: str = bl.BY_BU) -> dict | None:
    """One run of one scope: the All-BU table, every BU's detail, the totals.
    None when the run has no row in this scope (the app shows a notice).  Next Gen has no
    countries: a Business Unit's detail is cut by service and, *by* service, a service's
    by Business Unit."""
    cut = ("country_label" if scope != "next_gen" else
           "bu" if by == bl.BY_SERVICE else "service")
    summary, expanded_by_bu, auto_by_bu = (
        bl._nextgen_data(by_service=True) if by == bl.BY_SERVICE else bl._run_data(run, scope))
    if summary is None or summary.empty:
        return None
    display = summary[summary["Scope"] == bl._SCOPE_DISPLAY.get(scope, "Website")]
    if display.empty:
        return None
    empty_auto = pd.DataFrame(columns=bl._AUTO_SLIM_COLS)
    rows, frames, autos = [], [], []
    for _, r in display.iterrows():
        bu = str(r["BU"])
        expanded = expanded_by_bu.get((bu, scope))
        auto = auto_by_bu.get((bu, scope))
        auto = empty_auto if auto is None else auto
        entry: dict = {"bu": bu}
        if expanded is None or expanded.empty:
            # A BU listed with no case in the run (Extended Production Sanity
            # lists every BU): zeros, no detail.
            entry["stats"] = _pack({f: 0 for f in FIELDS})
        else:
            s = bl._stats(expanded, auto)
            # The table row and the detail come from the same call; a summary
            # that disagrees with it would be a bug in the app, not a rounding.
            if (int(r["Total"]), int(r["Automated"])) != (s["total"], s["automated"]):
                raise ExportError(f"{bu} {run}: the summary and the detail disagree")
            entry["stats"] = _pack(s)
            entry["countries"], entry["devices"], entry["cells"] = _cells(
                expanded.assign(country_label=expanded[cut]), auto)
            frames.append(expanded)
            autos.append(auto)
        st_ = dict(zip(FIELDS, entry["stats"]))
        headline = st_["cov_ex_partial"]
        entry["cov_color"] = coverage_health(headline)[1]
        entry["cov_ink"] = health_ink(entry["cov_color"])
        entry["real_ink"] = health_ink(coverage_health(st_["cov_total"])[1])
        entry["doable_ink"] = health_ink(coverage_health(st_["cov_automatable"])[1])
        share = _backlog_share(st_["backlog"], st_["total"])
        if share:
            entry["backlog_share"], entry["backlog_color"] = share
        rows.append(entry)
    if not frames:
        return None
    total = bl._stats(pd.concat(frames, ignore_index=True),
                      pd.concat(autos, ignore_index=True))
    return {"run": run, "by": by, "rows": rows, "total": _pack(total),
            "cut": {"bu": "Business Unit", "service": "Service"}.get(cut, "Country"),
            "bus": sum(1 for r in rows if r["stats"][0] and r["bu"] != nextgen_bs.NO_BU)}


def build_snapshot(now: datetime | None = None,
                   left_out: list[str] | None = None) -> dict:
    """Everything the page shows, read through the app's own functions.
    *left_out* collects the runs that have no row, so the command can name them."""
    scopes = []
    present = {r.scope for r in ALL_RULES} | (
        {"next_gen"} if nextgen_bs.configured() else set())
    for scope in SCOPES:
        if scope not in present:
            if left_out is not None:
                left_out.append(f"{bl._SCOPE_DISPLAY.get(scope, scope)} (no keys for it "
                                f"in the secrets)")
            continue
        runs = []
        for run in bl.runs_for(scope):
            entry = _run_entry(run, scope)
            if entry:
                runs.append(entry)
            elif left_out is not None:
                left_out.append(f"{bl._SCOPE_DISPLAY.get(scope, 'Website')} / {run}")
        if scope == "next_gen" and runs:
            runs.append(_run_entry(bl.RUN_BIG, scope, bl.BY_SERVICE) or {})
            for entry in runs:                # one run, two tables: named after the rows
                entry["run"] = f"By {entry['by']}"
                entry["notes"] = [n.replace("`", "") for n in bl._nextgen_notes()]
        if runs:
            scopes.append({"scope": bl._SCOPE_DISPLAY.get(scope, "Website"),
                           "runs": runs})
    if not scopes:
        raise ExportError("No baseline rows at all: refusing to write an empty page.")
    now = (now or datetime.now(timezone.utc)).astimezone()
    offset = now.strftime("%z")
    return {
        "generated": now.strftime("%d %b %Y, %H:%M") + f" (UTC{offset[:3]}:{offset[3:]})",
        "generated_iso": now.isoformat(timespec="seconds"),
        "fields": list(FIELDS),
        "scopes": scopes,
    }


# ── page ───────────────────────────────────────────────────────────────────────
def _css_vars() -> str:
    names = ("brand", "brand_soft", "ink", "text", "muted", "faint", "border",
             "border_2", "surface", "canvas", "grid")
    return ";".join(f"--{n.replace('_', '-')}:{COLORS[n]}" for n in names) + ";"


def render_html(data: dict) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(_DATA_SLOT) != 1 or template.count(_CSS_SLOT) != 1:
        raise ExportError("The page template lost its placeholders.")
    # `</` escaped so no string in the data can close the script element.
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/")
    return (template.replace(_CSS_SLOT, _css_vars())
                    .replace(_DATA_SLOT, payload))


def _secret_values() -> list[str]:
    """The hosts and the credentials, to look for in the page; [] when the secrets
    cannot be read (tests)."""
    try:
        creds = tr.TestRailCredentials.from_secrets()
    except Exception:                                                   # noqa: BLE001
        return []
    host = creds.base_url.split("://", 1)[-1].split("/", 1)[0]
    return [v for v in (host, creds.user, creds.api_key, *nextgen_bs._credentials())
            if v and len(str(v)) >= 4]


def _leaks(text: str, secrets: list[str]) -> list[str]:
    """What must never be in a page sent around by link."""
    found = []
    low = text.lower()
    for needle, what in (("testrail.io", "the TestRail host"),
                         ("authorization", "an Authorization header"),
                         ("http://", "a URL"), ("https://", "a URL"),
                         ("api_key", "an API key name"),
                         ("testrail_", "a secret's name")):
        if needle in low:
            found.append(what)
    if any(s.lower() in low for s in secrets):
        found.append("a TestRail credential or the host")
    return sorted(set(found))


def scan_report(text: str, words=("api", "key", "token", "authorization")) -> dict:
    """How often each word occurs (case-insensitive), with a little context
    around the first few hits — for the person who has to sign the file off."""
    low = text.lower()
    out = {}
    for w in words:
        hits, start = [], 0
        while (i := low.find(w, start)) != -1:
            hits.append(text[max(0, i - 25):i + len(w) + 25].replace("\n", " "))
            start = i + 1
        out[w] = {"count": len(hits), "examples": hits[:5]}
    return out


def write(data: dict, out_dir: Path) -> Path:
    page = render_html(data)
    leaks = _leaks(page, _secret_values())
    if leaks:
        raise ExportError("Not written: the page would contain " + ", ".join(leaks))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "index.html"
    path.write_text(page, encoding="utf-8")
    return path


# ── command ────────────────────────────────────────────────────────────────────
def _quiet_streamlit() -> None:
    """Outside `streamlit run` every cached call warns that there is no
    runtime; the warnings say nothing about the export."""
    for name in list(logging.root.manager.loggerDict):
        if name.startswith("streamlit"):
            logging.getLogger(name).setLevel(logging.ERROR)


def _ticker(stop: threading.Event, t0: float) -> None:
    while not stop.wait(30):
        print(f"  ... {tr.requests_served()} TestRail requests, "
              f"{int(time.time() - t0) // 60}m {int(time.time() - t0) % 60:02d}s",
              file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.static_export",
        description="Write a static snapshot of Automation Coverage to "
                    "exports/<date>/index.html.")
    parser.add_argument("--out", type=Path, default=None,
                        help="folder to write index.html in "
                             "(default: exports/<today>)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="  %(message)s")
    _quiet_streamlit()
    try:
        tr.TestRailCredentials.from_secrets()
    except tr.TestRailError as exc:
        print(f"{exc}\nThe export reads the same .streamlit/secrets.toml as "
              "`streamlit run app.py`.", file=sys.stderr)
        return 2

    print("Reading TestRail (once). At TestRail's rate limit this takes "
          "15 to 30 minutes...", file=sys.stderr, flush=True)
    t0, stop = time.time(), threading.Event()
    threading.Thread(target=_ticker, args=(stop, t0), daemon=True).start()
    left_out: list[str] = []
    try:
        data = build_snapshot(left_out=left_out)
    except (ExportError, tr.TestRailError, nextgen_bs.BrowserStackError) as exc:
        print(f"Export stopped: {exc}", file=sys.stderr)
        return 1
    finally:
        stop.set()
    out_dir = args.out or ROOT / "exports" / data["generated_iso"][:10]
    try:
        path = write(data, out_dir)
    except ExportError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Written {path} ({path.stat().st_size / 1024:.0f} KB, "
          f"{tr.requests_served()} TestRail requests, "
          f"{int(time.time() - t0)}s).", file=sys.stderr)
    if left_out:
        print("No rows, left out: " + ", ".join(left_out), file=sys.stderr)
    print("Words to check in the file (the host, URLs and credentials were "
          "already refused):", file=sys.stderr)
    for word, hit in scan_report(path.read_text(encoding="utf-8")).items():
        print(f"  {word}: {hit['count']}"
              + "".join(f"\n    ...{e}..." for e in hit["examples"]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
