"""Next Gen, read from BrowserStack Test Management.

The first project moved out of TestRail (import of 2026-11-30, project PR-182
"Microservices").  It was a beta next to a Microservices scope that went on reading
TestRail, frozen since the move, until 2026-12-22, when Matteo had that one removed
and chose the rule for this one.

THE RULE is the Website's: one row per case and country the case applies to
(`multi_countries`), automated where Java Country Coverage says the script runs, and
Coverage = automated rows over all of them.  The scope it replaced took its countries
from Java Country Coverage alone, a field filled in once a case is automated: it
measured what was done against itself, and read 95% on 122 of 520 cases.

READ-ONLY by construction: the one function that talks to BrowserStack issues a
GET, and there is no other.  The API key may be able to write; this code is not.

Like Martech, nothing here touches the TestRail pipeline — own session, own limit,
own caches.  This module turns BrowserStack's cases into the same frames the Website's
baseline is made of, so the table, the Business Unit's window, the downloads and the
coverage by area are the Backlog's and Coverage's own, not a second version of them.

Traps found while comparing the two tools, 2026-12-14:

* BrowserStack's built-in `automation_status` says "not automated" for the cases
  whose status is "Automated UAT" (96 of them).  The figures come from the custom
  field **Automation Status**, the one that came over from TestRail.
* The cases created in BrowserStack (TC-…) have no Automation Status and no
  country until somebody fills them in, so they are listed under Data quality instead
  of being silently left out.
* A reply without the fields this module counts is an ERROR, never a table of
  zeros: a renamed field must not be able to turn into "0 automated".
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

from .bu_rules import ALL_COUNTRY_TOKENS, AUTOMATED_VALUES
from .freshness import DAY_TTL, computed_cache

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

# The custom fields read, by their BrowserStack name (matched case-insensitively).
F_STATUS = "Automation Status"
F_APPLIES = "multi_countries"
F_COVERED = "Java Country Coverage"
F_DEPRECATED = "Deprecated"
F_BIG_FLAG = "Big No-Regression"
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
    big_flag: bool                        # the "Big No-Regression" checkbox
    applies: tuple[str, ...] = field(default=())     # countries it applies to
    covered: tuple[str, ...] = field(default=())     # countries it is automated in

    @property
    def created_in_browserstack(self) -> bool:
        return self.ident.upper().startswith("TC-")

    @property
    def counted(self) -> bool:
        """In the regression baseline: tagged, and not deprecated."""
        return self.regression and not self.deprecated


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
    """A country token in ONE spelling.  The two fields write some of them
    differently ("TPS UK" where a case applies, "TPSUK" where it is automated),
    and an unmatched spelling would read as not automated."""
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
        big_flag=_truthy(cf.get(F_BIG_FLAG.lower())),
        applies=_tokens(cf.get(F_APPLIES.lower())),
        covered=_tokens(cf.get(F_COVERED.lower())))


def _check_readable(cases: list[Case], raw_cases: list[dict] | None = None) -> None:
    """Refuse a reply that carries none of what the figures are made of.  A field
    renamed in BrowserStack would otherwise read as "nothing is automated"."""
    missing = [name for name, seen in (
        (F_STATUS, any(c.status for c in cases)),
        ("an Automated status", any(is_automated(c) for c in cases)),
        ("the API case type", any(c.type == "api" for c in cases)),
        (F_APPLIES, any(c.applies for c in cases)),
        (F_COVERED, any(c.covered for c in cases)),
        ("the big_regr tags", any(c.regression for c in cases))) if not seen]
    if missing:
        raise BrowserStackError(
            f"BrowserStack returned {len(cases):,} cases but none with "
            f"{', '.join(missing)}. Nothing is shown rather than counted as zero: a field "
            f"may have been renamed, or the API does not return it."
            + (f" [{_shape(raw_cases, [m for m in missing if m in (F_STATUS, F_APPLIES, F_COVERED)])}]"
               if raw_cases else ""))


# What is kept of a case: the steps and descriptions are most of the payload and
# nothing here shows them.
_KEPT = ("identifier", "title", "folder_id", "case_type", "priority", "tags")
_KEPT_FIELDS = tuple(f.lower() for f in (F_STATUS, F_APPLIES, F_COVERED, F_DEPRECATED,
                                         F_BIG_FLAG))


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
# A few at once: the documented limit is 300 a minute.
_FOLDER_WORKERS = 6
_MAX_FOLDERS = 2000


def _children(path: str) -> list[dict]:
    """Every folder *path* lists, over its pages."""
    found: list[dict] = []
    page: int | None = 1
    while page and len(found) < _MAX_FOLDERS:
        payload = _get(path, {"p": page, "page_size": _PAGE_SIZE})
        found += payload.get("folders") or []
        page = (payload.get("info") or {}).get("next")
    return found


@st.cache_data(ttl=DAY_TTL, show_spinner=False)
def _fetch_folders() -> dict[int, dict]:
    """{folder id: {"name", "parent_id"}} for the whole project."""
    root = f"/api/v2/projects/{PROJECT}/folders"
    out: dict[int, dict] = {}
    level = _children(root)
    with ThreadPoolExecutor(max_workers=_FOLDER_WORKERS) as pool:
        while level and len(out) < _MAX_FOLDERS:
            fresh = [f for f in level if int(f["id"]) not in out]      # never round in circles
            out |= {int(f["id"]): {"name": str(f.get("name") or ""),
                                   "parent_id": f.get("parent_id")} for f in fresh}
            nested = [int(f["id"]) for f in fresh if f.get("sub_folders_count")]
            level = [f for got in pool.map(
                lambda i: _children(f"{root}/{i}/sub-folders"), nested) for f in got]
    if not out:
        raise BrowserStackError(f"BrowserStack returned no folder for project {PROJECT}.")
    return out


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
# BrowserStack has no "service" field: the folder a case is in says it.  The names are
# those of the automation plan (Confluence, "NEXTGEN TEST Automation: Useful
# Information…", page 5610668174), the first pattern that matches the folder's path.
# "Store Locator" is the plan's Store Service, and its folder "Redesign - MVP2" the
# plan's Redesign: same tasks, same two Business Units.
_SERVICES: tuple[tuple[str, str], ...] = (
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
SERVICE_NAMES = tuple(name for _pattern, name in _SERVICES)
NO_SERVICE = "No folder"
# Folders that hold services without being one.
_CONTAINER_RE = re.compile(r"\bbaseline$|^nextgenification$", re.IGNORECASE)


def service_of(path: str) -> str:
    """The service a folder belongs to.  One the plan does not name keeps its folder's
    name: a new service is a new row, never a case lost or filed under another."""
    for pattern, name in _SERVICES:
        if re.search(pattern, path, re.IGNORECASE):
            return name
    return next((p for p in path.split(" > ") if p and not _CONTAINER_RE.search(p)), NO_SERVICE)


def _areas(paths: Mapping[int, str]) -> dict[int, str]:
    """{folder id: "Store Service MVP1 > NextGen Store Locator API tests > Error
    handling"}: the service first, then what tells its folders apart — the folders
    they all share would only repeat its name."""
    parts = {fid: path.split(" > ") for fid, path in paths.items()}
    by_service: dict[str, list[int]] = {}
    for fid, path in paths.items():
        by_service.setdefault(service_of(path), []).append(fid)
    return {fid: " > ".join([service, *parts[fid][len(os.path.commonprefix(
                [parts[f] for f in fids])):]])
            for service, fids in by_service.items() for fid in fids}


# ── the figures ───────────────────────────────────────────────────────────────
_AUTO = {v.lower() for v in AUTOMATED_VALUES}
# The Backlog's own categories, by BrowserStack's status.
_BY_STATUS = {"in progress": "in_progress", "to be updated": "to_be_updated",
              "automation not applicable": "not_applicable"}
DEVICE = "API"                # what the project tests; it has no desktop or mobile


def is_automated(case: Case) -> bool:
    return case.status.lower() in _AUTO


def _category(case: Case, here: bool) -> str:
    """What one (case, country) is.  *here*: the case is automated in this very
    country.  Automated only elsewhere is Partially Automated: a script exists and
    has to be extended, not written."""
    if is_automated(case):
        return "automated" if here else "partially_automated"
    if not case.status:
        return "unknown"
    return _BY_STATUS.get(case.status.lower(), "backlog")


_BU_OF_TOKEN = {
    "KVN": "Kruidvat", "KVBE": "Kruidvat", "TP": "Trekpleister",
    "IPXL NL": "ICI Paris XL", "IPXL BE": "ICI Paris XL", "IPXL LU": "ICI Paris XL",
    "WTR": "Watsons Turkey", "WTR_SPR": "Watsons Turkey", "UA": "Watsons Ukraine",
    "LV": "Drogas", "LT": "Drogas", "RU": "Drogas", "SD": "Superdrug", "SV": "Savers",
    "TPS UK": "The Perfume Shop", "TPS IE": "The Perfume Shop",
}
KNOWN_BUS = tuple(dict.fromkeys(_BU_OF_TOKEN.values()))
_ISO = {_token(t): iso for t, iso in ALL_COUNTRY_TOKENS.items()}


def bu_of(token: str) -> str:
    """The Business Unit of a country token, or "" when it is of none on this
    dashboard."""
    return _BU_OF_TOKEN.get(token, _BU_OF_TOKEN.get(token.removesuffix("_SPR"), ""))


def _every_token(case: Case) -> list[str]:
    """Every country *case* is about: where it applies, plus where it is automated
    (a script that runs in a country nobody ticked is still a script)."""
    return list(dict.fromkeys(case.applies + case.covered))


def _countries(case: Case) -> list[str]:
    """Those of the dashboard's Business Units."""
    return [t for t in _every_token(case) if bu_of(t)]


def elsewhere(case: Case) -> bool:
    """Whether every country *case* states is of no Business Unit on this
    dashboard.  Such a case is in no figure and in no list of things to complete;
    the page says how many there are.  A case that states none is not one of them."""
    return bool(_every_token(case)) and not _countries(case)


ROW_COLUMNS = ["bu", "case_id", "country_label", "device", "category"]


def baseline_rows(cases: Iterable[Case]) -> pd.DataFrame:
    """One row per regression case and country it applies to, classified: the frame
    the Website's baseline is.  Two codes of one country (Latvia's two locales) are
    one row, automated if either is, as there."""
    rows: dict[tuple[str, str, str], bool] = {}
    by_id: dict[str, Case] = {}
    for c in cases:
        if not c.counted:
            continue
        by_id[c.ident] = c
        for token in _countries(c):
            key = (bu_of(token), c.ident, _ISO.get(token, token))
            rows[key] = rows.get(key, False) or token in c.covered
    return pd.DataFrame(
        [(bu, ident, iso, DEVICE, _category(by_id[ident], here))
         for (bu, ident, iso), here in rows.items()], columns=ROW_COLUMNS)


@computed_cache(ttl=DAY_TTL, show_spinner=False)
def rows_by_bu() -> dict[str, pd.DataFrame]:
    """{Business Unit: its classified rows}.  A failure to read raises, so it is
    never what the cache keeps."""
    rows = baseline_rows(load()[0])
    return {str(bu): own.drop(columns="bu").reset_index(drop=True)
            for bu, own in rows.groupby("bu", sort=False)}


@computed_cache(ttl=DAY_TTL, show_spinner=False)
def rows_by_service() -> dict[str, pd.DataFrame]:
    """{service: its classified rows, with the Business Unit of each}, the largest
    first.  The very rows of `rows_by_bu`, cut the other way: the two tables add up to
    the same total.  Raises when the folders cannot be read."""
    cases, _read_at = load()
    rows, paths = baseline_rows(cases), folder_paths()
    service = {c.ident: service_of(paths.get(c.folder_id, "")) for c in cases}
    groups = rows.groupby(rows["case_id"].map(service), sort=True)
    return {str(name): own.reset_index(drop=True) for name, own in
            sorted(groups, key=lambda g: -len(g[1]))}


def is_service(name: str) -> bool:
    """Whether *name* — what the reader clicked — is a service and not a Business
    Unit.  No read: a Business Unit is one of a list, everything else is a folder."""
    return bool(name) and name not in KNOWN_BUS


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


def evidence(name: str) -> pd.DataFrame:
    """Every row of a Business Unit, or of a service, with the BrowserStack fields it
    was decided by: what the window's tiles download."""
    rows = rows_of(name)
    if rows.empty:
        return pd.DataFrame()
    by_id = {c.ident: c for c in load()[0]}
    paths = _paths_or_none()
    out = rows.rename(columns={"case_id": "Case ID", "country_label": "Country",
                               "bu": "Business Unit"})
    mine = [by_id[i] for i in out["Case ID"]]
    bus = list(out["Business Unit"]) if "Business Unit" in out else [name] * len(out)
    return out.assign(**{
        "Title": [c.title for c in mine],
        "Automation Status": [c.status or "not set" for c in mine],
        F_APPLIES: [", ".join(t for t in c.applies if bu_of(t) == bu)
                    for c, bu in zip(mine, bus, strict=True)],
        F_COVERED: [", ".join(t for t in c.covered if bu_of(t) == bu)
                    for c, bu in zip(mine, bus, strict=True)],
        "Type": [c.type for c in mine], "Priority": [c.priority for c in mine],
        "Service": [service_of(paths[c.folder_id]) if c.folder_id in paths else ""
                    for c in mine],
        "Area": [paths.get(c.folder_id, "") for c in mine],
        "BrowserStack Link": [case_url(c) for c in mine],
        "_cat": out["category"],
    }).drop(columns=["category", "device"])


def area_frame(name: str) -> pd.DataFrame:
    """The regression cases of a Business Unit or of a service with the service and
    the folder each is in, for the coverage by area."""
    wanted = set(rows_of(name)["case_id"])
    mine = [c for c in load()[0] if c.ident in wanted]
    paths = folder_paths()
    areas = _areas({f: paths[f] for f in {c.folder_id for c in mine} if f in paths})
    return pd.DataFrame(
        [(c.ident, areas.get(c.folder_id, NO_SERVICE), c.folder_id, folder_url(c.folder_id))
         for c in mine],
        columns=["case_id", "section_path", "section_id", "section_link"])


# ── what is missing in BrowserStack ───────────────────────────────────────────
def to_complete(cases: Iterable[Case]) -> dict[str, list[Case]]:
    """Cases the figures cannot count, or count only in part, by reason.  Nothing
    is left out of a total without being listed here."""
    live = [c for c in cases if not c.deprecated and not elsewhere(c)]
    nowhere = [c for c in live if c.regression and not _countries(c)]

    def not_applicable(c: Case) -> bool:
        return _BY_STATUS.get(c.status.lower()) == "not_applicable"
    return {
        "no_country": [c for c in nowhere if not not_applicable(c)],
        # Not to be automated: nobody owes them a country (32 of 37, 2026-12-22, and
        # empty in TestRail before the move as well).
        "na_no_country": [c for c in nowhere if not_applicable(c)],
        "no_coverage": [c for c in live if c.regression and is_automated(c) and not c.covered],
        "no_tag": [c for c in live if c.big_flag and not c.regression],
        "no_verdict": [c for c in live if c.regression and _countries(c) and not c.status],
        "no_status": [c for c in live if c.created_in_browserstack and not c.status
                      and not c.regression],
    }


def project_url() -> str:
    return f"{BASE_URL}/projects/{PROJECT_WEB_ID}/test-cases"


def folder_url(folder_id: int | None) -> str:
    return (f"{BASE_URL}/projects/{PROJECT_WEB_ID}/folder/{folder_id}/test-cases"
            if folder_id else "")


def case_url(case: Case) -> str:
    """The case in BrowserStack: its folder, filtered on its ID.  The page of one
    case needs an internal number the API does not give."""
    return f"{folder_url(case.folder_id) or project_url()}?q={case.ident}"


def unplaced(rows: pd.DataFrame) -> tuple[int, int]:
    """(rows, cases) that read Partially only because the case says Automated and names
    no country at all.  Said on the page: a service finished everywhere, whose cases do
    not say where, reads 0%, and the figure alone would not tell why."""
    if rows.empty:
        return 0, 0
    silent = {c.ident for c in load()[0] if is_automated(c) and not c.covered}
    found = rows["case_id"][rows["case_id"].isin(silent)]
    return len(found), found.nunique()


def cases_frame(cases: Iterable[Case]) -> pd.DataFrame:
    """*cases* as a table, each with a link to BrowserStack."""
    paths = _paths_or_none()
    return pd.DataFrame(
        [{"case": c.ident, "url": case_url(c),
          "service": service_of(paths[c.folder_id]) if c.folder_id in paths else "",
          "title": c.title, "type": c.type,
          "priority": c.priority, "automation status": c.status or "not set",
          "applies to": ", ".join(_countries(c)) or "no country",
          "automated in": ", ".join(t for t in c.covered if bu_of(t)) or "not stated"}
         for c in cases])


def probe_plan() -> list[str]:
    """TEMPORARY, for `?debug=1`: what the public API says of test plan TP-132.  Names
    and counts only; removed once the figures read the plan."""
    root = f"/api/v2/projects/{PROJECT}"

    def runs(d: dict) -> str:
        found = d.get("test_runs") or []
        first = {k: str(v)[:60] for k, v in (found[0] if found else {}).items()
                 if k != "assignee"}
        return (f"{len(found)} runs, info {d.get('info')}, "
                f"{[(r.get('identifier'), r.get('name')) for r in found][:60]}, first {first}")

    def plan(d: dict) -> str:
        body = d.get("test_plan") or d
        return str({k: (f"{len(v)} × {str(v[:2])[:200]}" if isinstance(v, list)
                        else str(v)[:120]) for k, v in body.items() if k != "assignee"})

    def tests(d: dict) -> str:
        found = d.get("test_cases") or []
        seen: dict[str, int] = {}
        for c in found:
            seen[str(c.get("latest_status"))] = seen.get(str(c.get("latest_status")), 0) + 1
        first = {k: str(v)[:60] for k, v in (found[0] if found else {}).items()
                 if k not in ("description", "steps", "preconditions", "assignee")}
        return f"{len(found)} tests, info {d.get('info')}, statuses {seen}, first {first}"

    out = []
    for path, params, say in (
            ("/test-plans/TP-132", {}, plan), ("/test-plans/TP-132/test-runs", {}, runs),
            ("/test-plans/STP-435", {}, plan), ("/test-plans/STP-435/test-runs", {}, runs),
            ("/test-plans", {"page_size": _PAGE_SIZE},
             lambda d: str([(p.get("identifier"), p.get("name")) for p in d.get("test_plans") or []])),
            ("/test-runs", {"page_size": _PAGE_SIZE}, runs),
            ("/test-runs/TR-514", {"minify": "true"}, lambda d: plan(d.get("test_run") or d)),
            ("/test-runs/TR-434/test-cases", {"page_size": _PAGE_SIZE}, tests),
            ("/test-runs/TR-514/test-cases", {"page_size": _PAGE_SIZE}, tests),
            ("/test-runs/TR-505/test-cases", {"page_size": _PAGE_SIZE, "minify": "true"}, tests)):
        try:
            # The page is public: no person's address on it.
            out.append(re.sub(r"[\w.+-]+@[\w.-]+", "(address)",
                              f"{path}: {say(_get(root + path, params))}"))
        except (BrowserStackError, KeyError, TypeError, ValueError) as exc:
            out.append(f"{path}: {type(exc).__name__} {exc}")
    return out
