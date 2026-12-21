"""Next Gen read from BrowserStack Test Management — a BETA section, on its own.

Next Gen is the first project moved from TestRail to BrowserStack (import of
2026-11-30, project PR-182 "Microservices").  The Microservices scope still reads
TestRail and is untouched by this module; this one exists next to it so the two
can be compared before anything is switched over (Matteo, 2026-12-14: "crea una
nuova sezione stub, non sovrascrivere quella attuale").

READ-ONLY by construction: the one function that talks to BrowserStack issues a
GET, and there is no other.  The API key may be able to write; this code is not.

Like Martech, nothing here touches the TestRail pipeline — own session, own
limit, own caches — and nothing is fetched at start up: the project is read when
somebody opens the section, in about nine requests.

Traps found while comparing the two tools, 2026-12-14:

* BrowserStack's built-in `automation_status` says "not automated" for the cases
  whose status is "Automated UAT" (96 of them).  The figures come from the custom
  field **Automation Status**, the one that came over from TestRail.
* The cases created in BrowserStack (TC-…) have no Automation Status and no
  country until somebody fills them in, so they are listed as work to do instead
  of being silently left out.
* A reply without the fields this module counts is an ERROR, never a table of
  zeros: a renamed field must not be able to turn into "0 automated".
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import requests
import streamlit as st

from .bu_rules import ALL_COUNTRY_TOKENS, AUTOMATED_VALUES, filter_conditional_tokens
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
    return (f"Next Gen (beta): username {'found' if user else 'MISSING'}, access key "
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


# ── the figures ───────────────────────────────────────────────────────────────
AUTOMATED, PARTIALLY, BACKLOG = "Automated", "Partially Automated", "Backlog"
IN_PROGRESS, TO_UPDATE, NOT_APPLICABLE = "In Progress", "To be Updated", "Not Applicable"
UNKNOWN = "Unknown"
CATEGORIES = (AUTOMATED, BACKLOG, IN_PROGRESS, PARTIALLY, TO_UPDATE, NOT_APPLICABLE, UNKNOWN)

_AUTO = {v.lower() for v in AUTOMATED_VALUES}
_BY_STATUS = {"in progress": IN_PROGRESS, "to be updated": TO_UPDATE,
              "automation not applicable": NOT_APPLICABLE}


def is_automated(case: Case) -> bool:
    return case.status.lower() in _AUTO


def _category(case: Case, here: bool) -> str:
    """What one (case, country) is.  *here*: the case is automated in this very
    country.  Automated only elsewhere is Partially Automated: a script exists and
    has to be extended, not written."""
    if is_automated(case):
        return AUTOMATED if here else PARTIALLY
    if not case.status:
        return UNKNOWN
    return _BY_STATUS.get(case.status.lower(), BACKLOG)


# The Microservices map, minus The Perfume Shop UK: the field says "TPSUK" and the
# rule knows only "TPSGB", so the Microservices scope drops those rows today.  They
# stay dropped here, or the comparison would not be like for like.
_LABEL_TODAY = {_token(t): lab for t, lab in ALL_COUNTRY_TOKENS.items()
                if _token(t) != "TPS UK"}


def same_rule_rows(cases: list[Case]) -> pd.DataFrame:
    """The rows the Microservices scope would count if it read BrowserStack, its
    quirks included — the like-for-like comparison with the section next door.

    Countries come from Java Country Coverage alone, and two countries with the
    same ISO code are one row; a case that is not of type API is Partially
    Automated at best, because the automated rule admits API cases only; ICI's LU
    counts only on Highest priority."""
    rows = []
    for c in cases:
        if not c.counted:
            continue
        labels = {_LABEL_TODAY[t] for t in filter_conditional_tokens(c.covered, c.priority)
                  if t in _LABEL_TODAY}
        rows += [(c.ident, lab, _category(c, here=c.type == "api")) for lab in labels]
    return pd.DataFrame(rows, columns=["Case", "Country", "Category"])


_BU_OF_TOKEN = {
    "KVN": "Kruidvat", "KVBE": "Kruidvat", "TP": "Trekpleister",
    "IPXL NL": "ICI Paris XL", "IPXL BE": "ICI Paris XL", "IPXL LU": "ICI Paris XL",
    "WTR": "Watsons Turkey", "WTR_SPR": "Watsons Turkey", "UA": "Watsons Ukraine",
    "LV": "Drogas", "LT": "Drogas", "RU": "Drogas", "SD": "Superdrug", "SV": "Savers",
    "TPS UK": "The Perfume Shop", "TPS IE": "The Perfume Shop",
}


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


def every_country_rows(cases: list[Case]) -> pd.DataFrame:
    """One row per regression case and country it applies to, automated or not."""
    rows = [(c.ident, t, bu_of(t), _category(c, here=t in c.covered))
            for c in cases if c.counted for t in _countries(c)]
    return pd.DataFrame(rows, columns=["Case", "Country", "BU", "Category"])


def coverage(counts: dict[str, int] | pd.Series) -> float:
    """Automated over every row, like the Coverage of the other sections."""
    total = sum(int(counts.get(c, 0)) for c in CATEGORIES)
    return round(100 * int(counts.get(AUTOMATED, 0)) / total, 1) if total else 0.0


def counts_of(rows: pd.DataFrame) -> dict[str, int]:
    found = rows["Category"].value_counts()
    return {c: int(found.get(c, 0)) for c in CATEGORIES}


def summary(rows: pd.DataFrame, order: Iterable[str] = ()) -> pd.DataFrame:
    """One line per Business Unit; *order* ranks them as the dashboard does."""
    rank = {b: i for i, b in enumerate(order)}
    out = []
    for bu in sorted(rows["BU"].unique(), key=lambda b: (rank.get(b, len(rank)), b)):
        mine = rows[rows["BU"] == bu]
        counts = counts_of(mine)
        out.append({"BU": bu, "Total": len(mine), **counts, "Coverage %": coverage(counts)})
    return pd.DataFrame(out, columns=["BU", "Total", *CATEGORIES, "Coverage %"])


# ── what is missing in BrowserStack ───────────────────────────────────────────
def to_complete(cases: list[Case]) -> dict[str, list[Case]]:
    """Cases the figures cannot count, or count only in part, by reason.  Nothing
    is left out of a total without being listed here."""
    live = [c for c in cases if not c.deprecated]
    return {
        "Created in BrowserStack without an Automation Status":
            [c for c in live if c.created_in_browserstack and not c.status],
        "Regression case with no country at all":
            [c for c in live if c.regression and not _countries(c)],
        "Automated regression case with no Java Country Coverage":
            [c for c in live if c.regression and is_automated(c) and not c.covered],
        "Big No-Regression ticked but no big_regr tag":
            [c for c in live if c.big_flag and not c.regression],
    }


def case_url(case: Case) -> str:
    """The case in BrowserStack: its folder, filtered on its ID.  The page of one
    case needs an internal number the API does not give."""
    folder = f"/folder/{case.folder_id}" if case.folder_id else ""
    return f"{BASE_URL}/projects/{PROJECT_WEB_ID}{folder}/test-cases?q={case.ident}"


def cases_frame(cases: list[Case]) -> pd.DataFrame:
    """*cases* as a table, each with a link to BrowserStack."""
    return pd.DataFrame(
        [{"Case": case_url(c), "Title": c.title, "Type": c.type, "Priority": c.priority,
          "Automation Status": c.status or "—", "Applies to": ", ".join(_countries(c)) or "—",
          "Automated in": ", ".join(c.covered) or "—"} for c in cases],
        columns=["Case", "Title", "Type", "Priority", "Automation Status", "Applies to",
                 "Automated in"])
