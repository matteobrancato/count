"""Next Gen, read from BrowserStack Test Management.

The first project moved out of TestRail (import of 2026-11-30, project PR-182
"Microservices").

THE RULE: test plan TP-132, "AQA: NextGen Automation Backlog", says what is to be
automated and what is.  It has a sub-plan per service and, in it, a run per Business
Unit; one row here is one test of one run, and the result it has there decides it:
Passed, Passed (stubbed) and Passed with issue are automated, Not Applicable is Not
Applicable, anything else is still to be automated (Matteo, 2026-12-22).  A test of the
plan's reference backlog that a service's run holds too is counted once, in the service.

Until that day the rows were the regression cases, one per country, read from the
cases' own fields.  The arithmetic was right and the fields were not: services the team
had finished read 0% because nobody had filled in the country, 214 tests of Form
Management were done in the plan and "Not automated" on the case, and 109 cases the
plan does not hold were in the total.  What the case says is still read, to list where
the two disagree (`disagreements`) and what the plan leaves out (`outside_the_plan`).

READ-ONLY by construction: the one function that talks to BrowserStack issues a
GET, and there is no other.  The API key may be able to write; this code is not.

Like Martech, nothing here touches the TestRail pipeline — own session, own limit,
own caches.  This module turns the plan into the same frames the Website's baseline is
made of, so the table, the Business Unit's window, the downloads and the coverage by
area are the Backlog's and Coverage's own, not a second version of them.

Traps, found by asking the API (2026-12-14 and 2026-12-22):

* TP-132 answers "no run": they are in its sub-plans, listed by `/sub-test-plans`,
  which the documentation does not mention.
* With `minify` a run's tests come under BrowserStack's own ids (TC-…) and not the ones
  everybody uses (C…, TestRail's), so it is not used.
* BrowserStack's built-in `automation_status` says "not automated" for the cases
  whose status is "Automated UAT": read the custom field **Automation Status**.
* A reply without what this module counts is an ERROR, never a table of zeros.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import requests
import streamlit as st

from .bu_rules import AUTOMATED_VALUES
from .freshness import DAY_TTL

logger = logging.getLogger(__name__)

# ── configuration ─────────────────────────────────────────────────────────────
BASE_URL = "https://test-management.browserstack.com"
PROJECT = "PR-182"            # the id the API takes
PROJECT_WEB_ID = 4381624      # the id the same project has in the address bar
# The documented name first, then the spellings people reach for.
SECRET_USERS = ("BROWSERSTACK_USERNAME", "BROWSERSTACK_USER", "BROWSERSTACK_USER_NAME")
SECRET_KEYS = ("BROWSERSTACK_ACCESS_KEY", "BROWSERSTACK_ACCESSKEY", "BROWSERSTACK_API_KEY",
               "BROWSERSTACK_KEY", "BROWSERSTACK_TOKEN")
SECRET_USER, SECRET_KEY = SECRET_USERS[0], SECRET_KEYS[0]

# The documented maximum, and the documented limit is 300 requests a minute.
_PAGE_SIZE = 300
_MAX_PAGES = 200              # a `next` that never ends must not loop forever
_ATTEMPTS = 4
_WORKERS = 6                  # requests at once, far from the limit

# The custom fields read, by their BrowserStack name (matched case-insensitively).
F_STATUS = "Automation Status"
F_APPLIES = "multi_countries"
F_DEPRECATED = "Deprecated"
_REGRESSION_TAGS = ("big_regr_desktop", "big_regr_mobile")


class BrowserStackError(RuntimeError):
    """BrowserStack could not be read.  The message is meant to be shown."""


def _all_secrets() -> Mapping:
    try:
        return st.secrets.to_dict()
    except Exception:                                                   # noqa: BLE001
        return {}          # no secrets file at all: the same as "not set"


def _named(table: Mapping, prefix: str = "") -> dict[str, str]:
    """{NAME: value} of every BrowserStack secret, wherever it was written.

    A line added at the END of the secrets belongs to the last `[table]` above it
    (TOML's rule, and the natural place to add one), so the tables are searched
    too; `[browserstack]` with a `username` in it reads as BROWSERSTACK_USERNAME.
    The top level wins over a table."""
    found: dict[str, str] = {}
    nested: dict[str, str] = {}
    for key, value in table.items():
        name = re.sub(r"[^A-Z0-9]+", "_", str(key).upper())
        if isinstance(value, Mapping):
            nested |= _named(value, name)
            continue
        if not name.startswith("BROWSERSTACK"):
            name = f"{prefix}_{name}"
        if name.startswith("BROWSERSTACK") and str(value).strip():
            found[name] = str(value).strip()
    return nested | found


def _credentials() -> tuple[str, str]:
    """(username, access key), each "" when it is not in the secrets."""
    named = _named(_all_secrets())
    return (next((named[n] for n in SECRET_USERS if n in named), ""),
            next((named[n] for n in SECRET_KEYS if n in named), ""))


def configured() -> bool:
    """True once the username and the access key are in the secrets.  The section
    appears in the scope switch only then, as Martech does."""
    return all(_credentials())


def setup_state() -> str:
    """What was found in the secrets, for `?debug=1`: NAMES only, never a value."""
    user, key = _credentials()
    names = ", ".join(sorted(_named(_all_secrets()))) or "none"
    return (f"Next Gen: username {'found' if user else 'MISSING'}, access key "
            f"{'found' if key else 'MISSING'} · BrowserStack names in the secrets: {names}")


# ── the client: one GET, and nothing else ─────────────────────────────────────
def _get(path: str, params: dict[str, Any]) -> dict:
    """GET *path* and return its JSON.  The only request this module can make."""
    user, key = _credentials()
    if not (user and key):
        raise BrowserStackError(f"{SECRET_USER} and {SECRET_KEY} must both be set in the "
                                f"app secrets.")
    for attempt in range(_ATTEMPTS):
        try:
            resp = requests.get(f"{BASE_URL}{path}", params=params, auth=(user, key),
                                headers={"Accept": "application/json"}, timeout=60)
        except requests.RequestException as exc:
            if attempt == _ATTEMPTS - 1:
                raise BrowserStackError(
                    f"BrowserStack is not reachable ({type(exc).__name__}).") from exc
            time.sleep(1 + attempt)
            continue
        if resp.status_code == 429:
            time.sleep(_retry_after(resp))
            continue
        if resp.status_code in (401, 403):
            raise BrowserStackError(
                f"BrowserStack refused the credentials (HTTP {resp.status_code}). Check "
                f"{SECRET_USER} and {SECRET_KEY} in the app secrets, and that the account "
                f"can open project {PROJECT}.")
        if not resp.ok:
            raise BrowserStackError(f"BrowserStack answered HTTP {resp.status_code} to "
                                    f"{path}.")
        try:
            return resp.json()
        except ValueError as exc:
            raise BrowserStackError(f"BrowserStack's answer to {path} was not JSON.") from exc
    raise BrowserStackError("BrowserStack kept refusing the requests (rate limit); try "
                            "again in a few minutes.")


def _retry_after(resp: requests.Response) -> float:
    try:
        return min(max(float(resp.headers.get("Retry-After", "10")), 1.0), 60.0)
    except ValueError:
        return 10.0


def _listed(path: str, key: str) -> list[dict]:
    """Every item *path* lists under *key*, over its pages.  Fewer than BrowserStack
    says there are is an error: a partial list is a wrong total."""
    found: list[dict] = []
    page: int | None = 1
    for _ in range(_MAX_PAGES):
        payload = _get(path, {"p": page, "page_size": _PAGE_SIZE})
        found += payload.get(key) or []
        info = payload.get("info") or {}
        page = info.get("next")
        if not page:
            break
    declared = int(info.get("count") or 0)
    if page or len(found) < declared:
        raise BrowserStackError(f"Only {len(found):,} of the {declared:,} items BrowserStack "
                                f"declares were read from {path}; nothing is shown.")
    return found


# ── the plan ──────────────────────────────────────────────────────────────────
PLAN = "TP-132"
# What each sub-plan is called on the page, by its name in the plan (`_key`), in the
# order of the table.  ALL of the plan is counted (Matteo, 2026-12-22): a sub-plan that is
# not here is counted too, under its own name.
REFERENCE = "Reference Backlog"
_SERVICE_OF_PLAN = {
    "storeservicemvp1": "Store Service MVP1", "storeservicemvp2": "Store Service MVP2",
    "storeserviceredesignmvp2": "Store Service Redesign",
    "addresslookup": "Address Lookup", "shoppinglist": "Shopping List",
    "waitingroom": "Waiting Room", "formmanagement": "Form Management",
    "formbuilder": "Form Builder", "ciam": "CIAM", "importer": "Importer",
    "[draft]cmsregressionrun": "CMS (draft)",
    "nextgenautomationbacklog[referencebacklogforthereports]": REFERENCE,
}
SERVICE_NAMES = tuple(_SERVICE_OF_PLAN.values())
# The first word a run's name has after its service's: "AQA: Shopping List DRG".
_BU_OF_RUN = {
    "DRG": "Drogas", "IPXL": "ICI Paris XL", "KV": "Kruidvat", "TP": "Trekpleister",
    "TPS": "The Perfume Shop", "SD": "Superdrug", "SV": "Savers",
    "WTR": "Watsons Turkey", "WUA": "Watsons Ukraine", "UA": "Watsons Ukraine",
}
# A run that covers its service for everybody at once, as Waiting Room's.
NO_BU = "Not split by BU"

_AUTOMATED_RESULTS = frozenset({"passed", "passed (stubbed)", "passed with issue"})
_NA_RESULTS = frozenset({"not applicable"})
# Still to be automated, like any other: named so that a NEW result can be told from them.
_OPEN_RESULTS = frozenset({"untested", "no-run", "blocked", "to-do", "retest", "in progress",
                           "skipped", "failed"})


def _result(raw: Any) -> str:
    """A result in one spelling: the API writes its own in lower case with underscores
    ("in_progress") and the project's as they are shown ("Passed (stubbed)")."""
    return " ".join(str(raw or "untested").replace("_", " ").split()).lower()


def category_of(result: str) -> str:
    """The Backlog's category for a result of the plan."""
    result = _result(result)
    return ("automated" if result in _AUTOMATED_RESULTS
            else "not_applicable" if result in _NA_RESULTS else "backlog")


def _name(raw: Any) -> str:
    return re.sub(r"^\s*AQA\s*:\s*", "", str(raw or ""), flags=re.IGNORECASE).strip()


def _key(name: str) -> str:
    """A name without what is written now one way, now the other: "AQA: Store Service
    Redesign MVP 2" is the plan of the run "AQA: Store Service Redesign MVP2 DRG"."""
    return "".join(_name(name).split()).lower()


def service_of_plan(name: str) -> str:
    """What a sub-plan is called on the page."""
    return _SERVICE_OF_PLAN.get(_key(name), _name(name))


def bu_of_run(run: str, plan: str) -> str:
    """The Business Unit of a run, from what its name adds to its sub-plan's: NO_BU
    when it adds nothing, "" when it is none of this dashboard's."""
    said, service = _name(run).split(), _key(plan)
    for n in range(len(said) + 1):
        if "".join(said[:n]).lower() == service:
            return _BU_OF_RUN.get(said[n].upper(), "") if n < len(said) else NO_BU
    return ""


def _address(item: dict) -> str:
    """The page of *item* as BrowserStack gives it: it is made of an internal number, so
    it cannot be built from the identifier.  Nothing but its own site is a link."""
    url = str((item.get("urls") or {}).get("self") or "")
    return url if url.startswith(f"{BASE_URL}/projects/") else ""


@st.cache_data(ttl=DAY_TTL, show_spinner=False)
def _fetch_plan() -> dict:
    """The plan as it is: {"plans": {id: name}, "runs": {id: (name, address)}, "tests":
    [plain dict, …], "read_at": …}.  Whole, the runs of no Business Unit here included:
    the page says how many tests they hold."""
    root = f"/api/v2/projects/{PROJECT}"
    plans = {str(p["identifier"]): str(p.get("name") or "")
             for p in _listed(f"{root}/test-plans/{PLAN}/sub-test-plans", "sub_test_plans")}
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        runs = [(plan, str(r["identifier"]), str(r.get("name") or ""), _address(r))
                for plan, found in zip(plans, pool.map(
                    lambda p: _listed(f"{root}/test-plans/{p}/test-runs", "test_runs"), plans),
                    strict=True) for r in found]
        read = pool.map(
            lambda r: _listed(f"{root}/test-runs/{r[1]}/test-cases", "test_cases"), runs)
        tests = [{"plan": plan, "run": run, "case_id": str(t.get("identifier") or ""),
                  "title": str(t.get("name") or ""), "result": str(t.get("latest_status") or ""),
                  "type": str(t.get("case_type") or ""), "priority": str(t.get("priority") or ""),
                  "folder_id": int((t.get("folder_path") or [0])[-1])}
                 for (plan, run, *_), found in zip(runs, read, strict=True) for t in found]
    data = {"plans": plans, "runs": {run: (name, url) for _p, run, name, url in runs},
            "tests": tests, "read_at": time.time()}
    _check_plan(data)
    return data


def _check_plan(data: dict) -> None:
    """Refuse a plan in which nothing has passed: results that were renamed must not
    read as a zero."""
    if not any(category_of(t["result"]) == "automated" for t in data["tests"]):
        raise BrowserStackError(f"No test of plan {PLAN} has passed: the results may have been "
                                f"renamed. Nothing is shown rather than counted as zero.")


def read_at() -> float:
    """When the plan was read."""
    return _fetch_plan()["read_at"]


def tests() -> pd.DataFrame:
    """Every test of the plan: where it is, its result and the Backlog's category.  `bu`
    is "" for a run of no Business Unit on this dashboard."""
    data = _fetch_plan()
    out = pd.DataFrame(data["tests"])
    bus = {run: bu_of_run(data["runs"][run][0], data["plans"][plan])
           for plan, run in out[["plan", "run"]].drop_duplicates().itertuples(index=False)}
    return out.assign(
        service=out["plan"].map({p: service_of_plan(n) for p, n in data["plans"].items()}),
        run_name=out["run"].map({run: name for run, (name, _url) in data["runs"].items()}),
        run_url=out["run"].map({run: url for run, (_name, url) in data["runs"].items()}),
        bu=out["run"].map(bus),
        category=out["result"].map(category_of))


def _of_a_bu_here() -> tuple[pd.DataFrame, pd.Series]:
    """(the tests of a Business Unit on this dashboard, which of them are repeated): the
    reference backlog holds cases that are in the run of a service as well."""
    every = tests()
    ours = every[every["bu"].ne("")]
    rows = list(zip(ours["service"], ours["case_id"], strict=True))
    held = {case for service, case in rows if service != REFERENCE and case}
    # A set and not `isin`: 12 ms a time on text, and the page asks five times.
    return ours, pd.Series([service == REFERENCE and case in held for service, case in rows],
                           index=ours.index, dtype=bool)


def counted() -> pd.DataFrame:
    """The tests the figures are made of: all but those of no Business Unit here, and a
    test of the reference backlog that a service has too is counted there, with the
    service's result (Matteo, 2026-12-22)."""
    ours, again = _of_a_bu_here()
    return ours[~again].reset_index(drop=True)


def repeated() -> pd.DataFrame:
    """The tests of the reference backlog left out because a service has them."""
    ours, again = _of_a_bu_here()
    return ours[again].reset_index(drop=True)


def not_counted() -> tuple[int, int]:
    """(tests, runs) of the plan for no Business Unit on this dashboard."""
    away = tests().query("bu == ''")
    return len(away), away["run"].nunique()


def without_tests() -> list[str]:
    """The services this module knows that have no test in the plan any more: the total
    went down for it, and the page has to say so."""
    there = set(_of_a_bu_here()[0]["service"])
    return [name for name in SERVICE_NAMES if name not in there]


def new_results() -> list[str]:
    """Results nobody has said how to count: they are in the work to do, and named."""
    known = _AUTOMATED_RESULTS | _NA_RESULTS | _OPEN_RESULTS
    return sorted({r for r in counted()["result"]
                   if _result(r) not in known and not _result(r).startswith("failed")})


# ── one case, as this module sees it ──────────────────────────────────────────
@dataclass(frozen=True)
class Case:
    ident: str                            # "C4716559" (TestRail's id) or "TC-…"
    title: str
    folder_id: int | None
    type: str                             # lower case: "api", "regression", …
    priority: str
    status: str                           # custom Automation Status, "" if not set
    regression: bool                      # carries a big_regr_… tag
    deprecated: bool
    applies: tuple[str, ...] = field(default=())     # countries it applies to


def _values(raw: Any) -> list[str]:
    """A multi-select's values, whatever shape the API gives them in.

    The documentation shows single values only, so the shapes a list can arrive
    in are all accepted: a list, a list of objects, a JSON list in a string, or
    values separated by commas or line breaks."""
    if raw is None or raw is False:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("["):
            try:
                return _values(json.loads(text))
            except ValueError:
                pass
        return [p.strip() for p in text.replace("\n", ",").split(",") if p.strip()]
    if isinstance(raw, dict):
        return _values(next((raw[k] for k in ("value", "name", "option_value") if k in raw),
                            None))
    if isinstance(raw, Iterable):
        return [v for item in raw for v in _values(item)]
    return [str(raw)]


def _truthy(raw: Any) -> bool:
    return raw is True or str(raw).strip().lower() in ("true", "yes", "1")


def _custom(case: dict) -> dict[str, Any]:
    """{field name in lower case: value} of a case's custom fields."""
    raw = case.get("custom_fields") or []
    pairs = raw.items() if isinstance(raw, dict) else (
        (f.get("name") or f.get("field_name"), _field_value(f)) for f in raw)
    return {str(name).strip().lower(): value for name, value in pairs if name}


def _field_value(entry: dict) -> Any:
    """A custom field's value.  BrowserStack's own pages send a multi-select with
    an empty `value` and the choices in `options`, so those are read when there
    is no value."""
    if entry.get("value") not in (None, "", []):
        return entry["value"]
    return next((entry[k] for k in ("values", "options", "option") if entry.get(k)),
                entry.get("value"))


def _shape(raw_cases: list[dict], names: Iterable[str]) -> str:
    """How BrowserStack sent the fields in *names*: the fullest example of each,
    so that a format this module does not read can be told from an empty field."""
    entries = [f for c in raw_cases for f in c.get("custom_fields") or [] if isinstance(f, dict)]
    said = []
    for name in names:
        mine = [f for f in entries if str(f.get("name") or f.get("field_name")).strip().lower()
                == name.lower()]
        example = max((repr(f) for f in mine), key=len, default="")
        said.append(f"{name}: in {len(mine):,} cases, e.g. {example[:220]}" if mine
                    else f"{name}: not in the reply")
    return " | ".join(said)


def _token(raw: str) -> str:
    """A country token in ONE spelling: some are written both ways ("TPS UK",
    "TPSUK"), and one not recognised would read as no Business Unit of ours."""
    compact = "".join(raw.split()).upper()
    return _SPELLING.get(compact, compact)


_SPELLING = {"TPSUK": "TPS UK", "TPSGB": "TPS UK", "TPSIE": "TPS IE", "IPXLNL": "IPXL NL",
             "IPXLBE": "IPXL BE", "IPXLLU": "IPXL LU"}


def _tokens(raw: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_token(v) for v in _values(raw)))


def parse(case: dict) -> Case:
    cf = _custom(case)
    tags = {v.strip().lower() for v in _values(case.get("tags"))}
    return Case(
        ident=str(case.get("identifier") or ""),
        title=str(case.get("title") or case.get("name") or ""),
        folder_id=case.get("folder_id"),
        type=str(case.get("case_type") or "").strip().lower(),
        priority=str(case.get("priority") or "").strip(),
        status=next(iter(_values(cf.get(F_STATUS.lower()))), ""),
        regression=any(t in tags for t in _REGRESSION_TAGS),
        deprecated=_truthy(cf.get(F_DEPRECATED.lower())),
        applies=_tokens(cf.get(F_APPLIES.lower())))


def _check_readable(cases: list[Case], raw_cases: list[dict] | None = None) -> None:
    """Refuse a reply that carries none of what is compared with the plan.  A field
    renamed in BrowserStack would otherwise read as "every case disagrees"."""
    missing = [name for name, seen in (
        (F_STATUS, any(c.status for c in cases)),
        ("an Automated status", any(is_automated(c) for c in cases)),
        (F_APPLIES, any(c.applies for c in cases)),
        ("the big_regr tags", any(c.regression for c in cases))) if not seen]
    if missing:
        raise BrowserStackError(
            f"BrowserStack returned {len(cases):,} cases but none with "
            f"{', '.join(missing)}: a field may have been renamed, or the API does not "
            f"return it."
            + (f" [{_shape(raw_cases, [m for m in missing if m in (F_STATUS, F_APPLIES)])}]"
               if raw_cases else ""))


# What is kept of a case: the steps and descriptions are most of the payload and
# nothing here shows them.
_KEPT = ("identifier", "title", "folder_id", "case_type", "priority", "tags")
_KEPT_FIELDS = tuple(f.lower() for f in (F_STATUS, F_APPLIES, F_DEPRECATED))


def _slim(case: dict) -> dict:
    cf = _custom(case)
    return {**{k: case.get(k) for k in _KEPT},
            "custom_fields": {k: cf[k] for k in _KEPT_FIELDS if k in cf}}


# Downloaded data: plain @st.cache_data, cleared by the daily rollover or ↻.  A
# failure raises, so it is never cached for the day.  Plain dicts, not `Case`
# objects: the cache outlives a deploy, and an object pickled by the old code has
# the old code's attributes.
@st.cache_data(ttl=DAY_TTL, show_spinner=False)
def _fetch_raw() -> dict:
    """{"cases": [plain dict, …], "read_at": …}: every case of the project."""
    by_id: dict[str, dict] = {}
    as_sent: list[dict] = []
    declared = 0
    page: int | None = 1
    for _ in range(_MAX_PAGES):
        payload = _get(f"/api/v2/projects/{PROJECT}/test-cases",
                       {"p": page, "page_size": _PAGE_SIZE})
        for raw in payload.get("test_cases") or []:
            as_sent.append({"custom_fields": raw.get("custom_fields")})
            by_id[str(raw.get("identifier"))] = _slim(raw)
        info = payload.get("info") or {}
        declared = int(info.get("count") or 0)
        page = info.get("next")
        if not page:
            break
    else:
        raise BrowserStackError("BrowserStack's list of cases did not end; nothing is shown.")
    cases = list(by_id.values())
    if not cases:
        raise BrowserStackError(f"BrowserStack returned no case for project {PROJECT}.")
    # A case added while the pages were being read moves the count by one or two;
    # more than that is a partial list, and a partial list is a wrong total.
    if abs(declared - len(cases)) > max(5, declared // 100):
        raise BrowserStackError(f"Only {len(cases):,} of the {declared:,} cases BrowserStack "
                                f"declares were read; nothing is shown.")
    _check_readable([parse(c) for c in cases], as_sent)
    return {"cases": cases, "read_at": time.time()}


def load() -> tuple[list[Case], float]:
    """Every case of the project, and the moment they were read."""
    data = _fetch_raw()
    cases = [parse(c) for c in data["cases"]]
    # Again, on the copy: after a deploy it may predate a field read since.
    _check_readable(cases)
    return cases, data["read_at"]


# ── the folders ───────────────────────────────────────────────────────────────
# A case names its folder by id only, and the API lists one level at a time: the
# tree is one request per folder that has sub-folders (27 of 127, 2026-12-22).
_MAX_FOLDERS = 2000


@st.cache_data(ttl=DAY_TTL, show_spinner=False)
def _fetch_folders() -> dict[int, dict]:
    """{folder id: {"name", "parent_id"}} for the whole project."""
    root = f"/api/v2/projects/{PROJECT}/folders"
    out: dict[int, dict] = {}
    level = _listed(root, "folders")
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        while level and len(out) < _MAX_FOLDERS:
            fresh = [f for f in level if int(f["id"]) not in out]      # never round in circles
            out |= {int(f["id"]): {"name": str(f.get("name") or ""),
                                   "parent_id": f.get("parent_id")} for f in fresh}
            nested = [int(f["id"]) for f in fresh if f.get("sub_folders_count")]
            level = [f for got in pool.map(
                lambda i: _listed(f"{root}/{i}/sub-folders", "folders"), nested) for f in got]
    if not out:
        raise BrowserStackError(f"BrowserStack returned no folder for project {PROJECT}.")
    return out


def forget() -> None:
    """Have the plan, the cases and the folders read again when they are next asked for."""
    for read in (_fetch_plan, _fetch_raw, _fetch_folders):
        read.clear()


def folder_paths() -> dict[int, str]:
    """{folder id: "Baseline > Stock service > Swagger"}, the shape the coverage by
    area reads TestRail's sections in."""
    folders = _fetch_folders()

    def path(fid: int | None) -> str:
        names: list[str] = []
        while fid in folders and len(names) < 50:
            names.append(folders[fid]["name"].replace(" > ", " / ").strip())
            fid = folders[fid]["parent_id"]
        return " > ".join(reversed(names))
    return {fid: path(fid) for fid in folders}


# ── the services ──────────────────────────────────────────────────────────────
# The service of a case that is in no run: BrowserStack has no field for it, the folder
# says it.  The names are those of the automation plan (Confluence, "NEXTGEN TEST
# Automation: Useful Information…", page 5610668174), the first pattern that matches the
# folder's path.  "Store Locator" is the plan's Store Service.
_FOLDER_SERVICES: tuple[tuple[str, str], ...] = (
    (r"store locator.*backoffice", "Unified Backoffice"),
    (r"store locator.*redesign", "Store Service Redesign"),
    (r"store locator.*mvp ?2", "Store Service MVP2"),
    (r"store locator", "Store Service MVP1"),
    (r"shopping list", "Shopping List"),
    (r"waiting room", "Waiting Room"),
    (r"form builder", "Form Builder"),
    (r"forms?[- ]management", "Form Management"),
    (r"address ?lookup", "Address Lookup"),
    (r"nextgen importer", "Importer"),
    (r"\bciam\b", "CIAM"),
)
NO_SERVICE = "No folder"
# Folders that hold services without being one.
_CONTAINER_RE = re.compile(r"\bbaseline$|^nextgenification$", re.IGNORECASE)


def service_of(path: str) -> str:
    """The service a folder belongs to; one without a pattern keeps its folder's name."""
    for pattern, name in _FOLDER_SERVICES:
        if re.search(pattern, path, re.IGNORECASE):
            return name
    return next((p for p in path.split(" > ") if p and not _CONTAINER_RE.search(p)), NO_SERVICE)


# ── the figures ───────────────────────────────────────────────────────────────
DEVICE = "API"                # what the project tests; it has no desktop or mobile
ROW_COLUMNS = ["bu", "service", "case_id", "country_label", "device", "category"]
KNOWN_BUS = tuple(dict.fromkeys(_BU_OF_RUN.values()))


def _rows() -> pd.DataFrame:
    """`counted` in the shape of the Website's baseline.  A run is a Business Unit's,
    not a country's, so there is no country to show."""
    return counted().assign(country_label="", device=DEVICE)[ROW_COLUMNS]


def rows_by_bu() -> dict[str, pd.DataFrame]:
    """{Business Unit: its classified rows, with the service of each}."""
    return {str(bu): own.drop(columns="bu").reset_index(drop=True)
            for bu, own in _rows().groupby("bu", sort=False)}


def rows_by_service() -> dict[str, pd.DataFrame]:
    """{service: its classified rows, with the Business Unit of each}, in the order of
    SERVICE_NAMES and then any other.  The very rows of `rows_by_bu`, cut the other way."""
    groups = dict(iter(_rows().groupby("service")))
    names = [n for n in SERVICE_NAMES if n in groups]
    return {name: groups[name].drop(columns="service").reset_index(drop=True)
            for name in names + sorted(set(groups) - set(names))}


def is_service(name: str) -> bool:
    """Whether *name* — what the reader clicked — is a service and not a Business Unit."""
    return bool(name) and name not in KNOWN_BUS and name != NO_BU


def _tests_of(name: str) -> pd.DataFrame:
    rows = counted()
    return rows[rows["service" if is_service(name) else "bu"].eq(name)].reset_index(drop=True)


def rows_of(name: str) -> pd.DataFrame:
    """The classified rows of a Business Unit or of a service."""
    found = (rows_by_service() if is_service(name) else rows_by_bu()).get(name)
    return pd.DataFrame(columns=ROW_COLUMNS) if found is None else found


def _paths_or_none() -> dict[int, str]:
    """The folders where they are a detail: without them the figures still stand."""
    try:
        return folder_paths()
    except BrowserStackError:
        logger.warning("Next Gen folders could not be read; going on without them")
        return {}


def _statuses_or_none() -> dict[str, str]:
    """{case: its own Automation Status}, where that is a detail as well."""
    try:
        return {c.ident: c.status or "not set" for c in load()[0]}
    except BrowserStackError:
        logger.warning("Next Gen cases could not be read; going on without them")
        return {}


def evidence(name: str) -> pd.DataFrame:
    """Every row of a Business Unit, or of a service, with the run and the result it was
    decided by: what the window's tiles download."""
    mine = _tests_of(name)
    if mine.empty:
        return pd.DataFrame()
    paths, status = _paths_or_none(), _statuses_or_none()
    return pd.DataFrame({
        "Case ID": mine["case_id"], "Title": mine["title"],
        "Business Unit": mine["bu"], "Service": mine["service"],
        "Result in the plan": mine["result"], "Run": mine["run"], "Run name": mine["run_name"],
        "Automation Status of the case": mine["case_id"].map(status).fillna("not read"),
        "Type": mine["type"], "Priority": mine["priority"],
        "Area": mine["folder_id"].map(paths).fillna(""),
        "BrowserStack Link": mine["run_url"], "_cat": mine["category"]})


def area_frame(name: str) -> pd.DataFrame:
    """The cases of a Business Unit or of a service with the service and the folder each
    is in, for the coverage by area.  The service first, then what tells its folders
    apart: the ones they all share would only repeat its name."""
    mine = _tests_of(name).drop_duplicates("case_id")
    paths = folder_paths()
    parts = mine["folder_id"].map(lambda f: paths.get(f, NO_SERVICE).split(" > "))
    shared = {service: len(os.path.commonprefix(list(own)))
              for service, own in parts.groupby(mine["service"])}
    return pd.DataFrame({
        "case_id": mine["case_id"],
        "section_path": [" > ".join([service, *own[shared[service]:]])
                         for service, own in zip(mine["service"], parts, strict=True)],
        "section_id": mine["folder_id"], "section_link": mine["folder_id"].map(folder_url)})


# ── where the plan and the cases do not say the same ──────────────────────────
_AUTO = {v.lower() for v in AUTOMATED_VALUES}
_NOT_APPLICABLE = "automation not applicable"
_BU_OF_TOKEN = {
    "KVN": "Kruidvat", "KVBE": "Kruidvat", "TP": "Trekpleister",
    "IPXL NL": "ICI Paris XL", "IPXL BE": "ICI Paris XL", "IPXL LU": "ICI Paris XL",
    "WTR": "Watsons Turkey", "WTR_SPR": "Watsons Turkey", "UA": "Watsons Ukraine",
    "LV": "Drogas", "LT": "Drogas", "RU": "Drogas", "SD": "Superdrug", "SV": "Savers",
    "TPS UK": "The Perfume Shop", "TPS IE": "The Perfume Shop",
}


def is_automated(case: Case) -> bool:
    return case.status.lower() in _AUTO


def bu_of(token: str) -> str:
    """The Business Unit of a country token, or "" when it is of none on this
    dashboard."""
    return _BU_OF_TOKEN.get(token, _BU_OF_TOKEN.get(token.removesuffix("_SPR"), ""))


def disagreements(name: str = "") -> pd.DataFrame:
    """The counted tests whose case says otherwise: automated in the plan and not on the
    case, or still to be done in the plan and automated on the case.  The figures follow
    the plan; one of the two is out of date.  *name*: of one Business Unit or service."""
    mine = _tests_of(name) if name else counted()
    known = {c.ident: c for c in load()[0]}
    mine = mine[mine["case_id"].isin(known) & mine["category"].ne("not_applicable")]
    says = mine["case_id"].map(lambda i: is_automated(known[i])).astype(bool)
    return mine.assign(status=mine["case_id"].map(lambda i: known[i].status or "not set"))[
        says.ne(mine["category"].eq("automated"))].reset_index(drop=True)


def outside_the_plan() -> pd.DataFrame:
    """The regression cases that could be automated and are in no run of the plan: in no
    figure, because the plan decides what is in it."""
    held, paths = set(tests()["case_id"]), _paths_or_none()
    return pd.DataFrame([
        {"case": c.ident, "url": case_url(c), "service": service_of(paths.get(c.folder_id, "")),
         "title": c.title, "automation status": c.status or "not set",
         "folder": paths.get(c.folder_id, "")}
        for c in load()[0]
        if c.regression and not c.deprecated and c.ident not in held
        and c.status.lower() != _NOT_APPLICABLE
        and (not c.applies or any(bu_of(t) for t in c.applies))])


def disagreement_list() -> pd.DataFrame:
    """`disagreements`, one line per case and result, with the runs it is about."""
    found = disagreements()
    if found.empty:
        return pd.DataFrame()
    by_id = {c.ident: c for c in load()[0]}
    keys = ["service", "case_id", "title", "result", "status"]
    return pd.DataFrame([
        {"case": case, "url": case_url(by_id[case]), "service": service, "title": title,
         "result in the plan": result.capitalize(), "status of the case": status,
         "runs": ", ".join(sorted(own["bu"]))}
        for (service, case, title, result, status), own in found.groupby(keys, sort=True)])


# ── links ─────────────────────────────────────────────────────────────────────
def project_url() -> str:
    return f"{BASE_URL}/projects/{PROJECT_WEB_ID}/test-cases"


def folder_url(folder_id: int | None) -> str:
    return (f"{BASE_URL}/projects/{PROJECT_WEB_ID}/folder/{folder_id}/test-cases"
            if folder_id else "")


def case_url(case: Case) -> str:
    """The case in BrowserStack: its folder, filtered on its ID.  The page of one
    case needs an internal number the API does not give."""
    return f"{folder_url(case.folder_id) or project_url()}?q={case.ident}"
