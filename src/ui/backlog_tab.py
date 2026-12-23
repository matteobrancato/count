"""Backlog & Coverage tab — big_regr regression baseline.

Baseline definition
───────────────────
  A case enters the baseline if it has the label "big_regr_desktop" and/or
  "big_regr_mobile" in the TestRail Labels field (non-deprecated).

Device expansion
────────────────
  Comes from the labels, NOT from the Device field:
    big_regr_desktop only  → one Desktop row
    big_regr_mobile  only  → one Mobile row
    both labels            → one Desktop row + one Mobile row

Country expansion
─────────────────
  multi_countries, filtered to the BU's tokens

Classification (per expanded row)
──────────────────────────────────
  Precedence, first match wins:
  to_be_updated  → any status field = "To be updated".  Beats `automated`: the
                   tool fields say whether a script EXISTS, the manual QAs write
                   this one when the test itself has changed, so a script that
                   no longer matches its test is work to do, not coverage.  The
                   row keeps `_automated_row` so To be Updated can report how much
                   of it is maintenance rather than new automation.
  automated      → (case_id, country_label, device) is in evaluate_rules().automated
  not_applicable → any status field = "Automation not applicable"
  backlog        → any other non-empty, non-automated status, and the case is
                   automated NOWHERE
  partially_auto → same, or no status at all, but the case IS automated on some
                   other country / device — only that combination is missing
  unknown        → no status explains the row AND the case is automated nowhere

Counts
──────
  Expanded  = one row per (case_id × country_label × device) — shown as main number
  Unique    = distinct case_id values within each category — shown in small text below

Scopes
──────
  website            : the big_regr label baseline described above.
  next_gen           : the tests of plan TP-132 in BrowserStack, one per Business
                       Unit run, built by `nextgen_bs.rows_by_bu` into the same frames.
  mobile_app         : a PRIORITY-based baseline (High/Highest), counted per
                       case × platform × market — see `_expand_mapp_baseline`.  It is served
                       by its own `_mapp_backlog_data()` so the Website's
                       numbers are never affected by it.
"""
from __future__ import annotations

import html
import logging
import re

import pandas as pd
import streamlit as st

from .. import automation_save, freshness, jira_client, nextgen_bs
from .. import testrail_client as tr
from ..bu_rules import (
    ALL_COUNTRY_TOKENS,
    ALL_RULES,
    AUTOMATED_VALUES,
    EXT_PROD_SANITY_LABEL,
    MAPP_MARKETS,
    MAPP_PLATFORMS,
    MOBILE_APP_BUS,
    PLAYWRIGHT_LABEL,
    PROD_SANITY_LABEL,
    SANITY_TESTIM_BUS,
    SMALL_NR_FIELDS,
    WEBSITE_BUS,
    filter_conditional_tokens,
)
from ..freshness import DAY_TTL, computed_cache
from ..rules_engine import _apply_framework_precedence, evaluate_rules
from . import bu_popup, choice, global_filter, martech_tab
from .styles import (
    BACKLOG_OK_PCT,
    COLORS,
    COVERAGE_TARGET,
    COVERAGE_WARN,
    coverage_health,
    health_ink,
    section_title,
    stat_card,
)

logger = logging.getLogger(__name__)

# ── constants ─────────────────────────────────────────────────────────────────
# Baseline labels (website regression: desktop / mobile BROWSER view).
# Mobile App deliberately does NOT use these: it has no big_regr label, so its
# baseline is priority-based (see `_MAPP_PRIORITIES` / `_expand_mapp_baseline`).
_LABEL_DESKTOP = "big_regr_desktop"
_LABEL_MOBILE  = "big_regr_mobile"

# Production Sanity: an INDEPENDENT baseline that may overlap the regression one.
# A case carrying both labels is counted in both — "100 automated, 5 of them
# prod sanity" means 100 and 5, not 95 and 5.
#
# One definition, shared with the engine: the same label also drives
# `is_prod_sanity`, so the Coverage tab's Production Sanity view and the
# baseline here can never disagree.
_LABEL_PROD_SANITY = PROD_SANITY_LABEL
# Extended Production Sanity: one more independent baseline, built the same way.
_LABEL_EXT_PROD_SANITY = EXT_PROD_SANITY_LABEL

# The rules' own list, not a copy: a second list is how "Automated Prod" came to
# mean automated here and not in the Java rules.
_STATUS_AUTO: frozenset[str] = frozenset(AUTOMATED_VALUES)
_STATUS_NA: set[str] = {
    "Automation not applicable",
}
# "To be updated" — a test that was automated but needs maintenance.  Split out
# of Backlog into its own category.  Matched NORMALISED (strip + lowercase) so
# casing/spacing variants of the TestRail label still hit.
_STATUS_TO_UPDATE: set[str] = {
    "to be updated",
}
# "In progress" — a script is being written (or rewritten): not automated yet,
# but not a script nobody has started either.  Shown beside the Backlog, not in it
# (Matteo, 2026-11-02).  Normalised like "To be updated".
_STATUS_IN_PROGRESS: set[str] = {
    "in progress",
}

# Mobile-App baseline membership: cases with one of these priorities (there is
# no big_regr label for MAPP — priority IS the baseline definition).  Matched
# normalised (strip + lowercase).
_MAPP_PRIORITIES: set[str] = {"high", "highest"}


# Which status field owns a device row.  Used both when classifying (a TestIM
# case is judged per device) and when explaining that classification in the
# export, so the two can never tell different stories.
_DEVICE_STATUS_COL = {
    "Desktop": "status_Automation Status Testim Desktop",
    "Mobile":  "status_Automation Status Testim Mobile View",
}


def _read_status_cols(raw: pd.DataFrame, rules: list) -> list[str]:
    """The status columns THIS BU is decided by, and no others.

    TestRail custom fields are global, so a case in the TPS suite can carry a
    value in `Automation Status SD`.  Scanning every `status_*` column let one
    BU's field classify another BU's rows — a Perfume Shop case whose own field
    was empty came out Not Applicable because Superdrug's said so, and the
    export honestly reported that field as the one that decided it.
    """
    wanted = {f"status_{lbl}" for r in rules
              if (lbl := getattr(r, "status_field_label", None))}
    return [c for c in raw.columns if c in wanted]


def _label_gates(rules: list, col: str) -> list[set[str]]:
    """The label sets that let a case's value in status column *col* count,
    one per rule reading that field; an empty set (an ungated rule) admits
    every case.  Like the rules engine, a gate needs ALL its labels."""
    return [{str(w).strip().lower() for w in getattr(r, "labels_filter", []) or []}
            for r in rules
            if f"status_{getattr(r, 'status_field_label', '')}" == col]


def _is_to_update(series: pd.Series) -> pd.Series:
    """Boolean mask: status value equals a 'To be updated' label (normalised)."""
    return series.notna() & series.astype(str).str.strip().str.lower().isin(_STATUS_TO_UPDATE)


def _is_in_progress(series: pd.Series) -> pd.Series:
    """Boolean mask: status value is "In progress" (normalised)."""
    return series.notna() & series.astype(str).str.strip().str.lower().isin(_STATUS_IN_PROGRESS)


def _has_label(raw: pd.DataFrame, label: str) -> pd.Series:
    """Boolean mask: the case carries *label* (matched like the rules engine does,
    case-insensitively)."""
    want = label.strip().lower()
    return raw["labels"].map(
        lambda ls: isinstance(ls, list) and any(str(x).strip().lower() == want for x in ls))

COUNTRY_NAMES: dict[str, str] = {
    "BE": "Belgium",    "GB": "United Kingdom", "IE": "Ireland",
    "LT": "Lithuania",  "LU": "Luxembourg",     "LV": "Latvia",
    "NL": "Netherlands", "TR": "Turkey",        "UA": "Ukraine",
    "UK": "United Kingdom",
}


# ── load ──────────────────────────────────────────────────────────────────────
def _load_scope(scope: str) -> tuple[pd.DataFrame, pd.DataFrame, list]:
    """Load ALL rules for a scope in ONE evaluate_rules call.

    Uses the same rule-name tuple as the Overview tab, so both tabs share
    a single @st.cache_data entry — no redundant processing.
    """
    rules  = [r for r in ALL_RULES if r.scope == scope]
    result = evaluate_rules(tuple(r.name for r in rules))
    raw    = result.raw_cases
    auto   = result.automated
    if not raw.empty:
        raw = raw[~raw["deprecated"]].reset_index(drop=True)
    return raw, auto, rules


def _filter_bu(
    raw: pd.DataFrame,
    auto: pd.DataFrame,
    rules: list,
    bu: str,
) -> tuple[pd.DataFrame, pd.DataFrame, list]:
    """Slice scope-wide DataFrames down to a single BU."""
    rules_bu   = [r for r in rules if r.bu == bu]
    suite_ids  = {r.suite_id for r in rules_bu}
    raw_bu     = raw[raw["suite_id"].isin(suite_ids)]  if not raw.empty  else raw
    auto_bu    = auto[auto["bu"] == bu]                if not auto.empty else auto
    return raw_bu, auto_bu, rules_bu


def _scoped_bus() -> list[tuple[str, str]]:
    """Return [(bu, scope), ...] for the Website's BUs."""
    return [(bu, "website") for bu in WEBSITE_BUS]


# ── sanity baselines: what counts as automated ────────────────────────────────
_TESTIM_FRAMEWORKS = frozenset({"testim_desktop", "testim_mobile"})


def _sanity_rules(rules: list, bu: str) -> list:
    """The rules a sanity baseline reads for *bu*: every rule where production
    sanity runs in Testim (`SANITY_TESTIM_BUS`), every rule but the Testim
    pair elsewhere.

    Dropping the pair from the RULES, not only from the automated rows, is what
    keeps the rest consistent: the Testim fields no longer classify the rows
    either, so a sanity case automated only in Testim is read from the generic
    field — Backlog where it says "Ready to be automated", Not Applicable where
    it says "Automation not applicable" — and is not "partially automated" by
    a regression script.
    """
    if bu in SANITY_TESTIM_BUS:
        return rules
    return [r for r in rules
            if getattr(r, "framework", "") not in _TESTIM_FRAMEWORKS]


def _sanity_automated(auto: pd.DataFrame, raw: pd.DataFrame, rules: list,
                      bu: str) -> pd.DataFrame:
    """*bu*'s automated rows as a sanity baseline counts them.

    The rows only a Testim rule produced are dropped, and the framework is
    decided again among the rules left: `rules_engine` had given every row of
    a (case, country, device) the newest tool, so a row covered by Testim AND
    the generic field read TestIM.  For a sanity baseline it is Java — or
    Playwright, by the case's label.  Drogas, 2026-10-20: 14 rows.

    Needs the rows UNdeduplicated: once only one row per (case, country,
    device) is left, which rules covered it can no longer be told.
    """
    kept = _sanity_rules(rules, bu)
    if len(kept) == len(rules) or auto.empty:
        return auto
    own = {r.name: r.framework for r in kept}
    rows = auto[auto["rule_name"].isin(own)]
    return _apply_framework_precedence(
        rows.assign(framework=rows["rule_name"].map(own)), raw)


# ── expansion ─────────────────────────────────────────────────────────────────
# The field a baseline takes its countries from.
COUNTRY_COL = "multi_countries"


def _expand_baseline(raw: pd.DataFrame, rules: list,
                     *, member_label: str | tuple[str, ...] | None = None) -> pd.DataFrame:
    """Expand baseline cases into (case_id × country_label × device) rows.

    *member_label* selects the baseline.  None keeps the regression one exactly
    as it was: membership and devices both come from the big_regr labels.  Given
    a label (Production Sanity, Extended Production Sanity), membership comes
    from THAT label and the devices from the TestRail **Device** field, even on
    a case that also carries big_regr labels: a sanity label says nothing about
    the device, unlike big_regr_desktop / big_regr_mobile (Svitlana, via Matteo,
    2026-10-20).  Until then the big_regr labels won when present.  Several
    labels (a tuple) take a case carrying ANY of them, once — the combined view
    of Production Sanity and Extended Production Sanity.
    """
    _empty = pd.DataFrame(columns=["case_id", "country_label", "device",
                                   "_cat_base", "_tool_automated"])
    members = ({member_label} if isinstance(member_label, str)
               else set(member_label or ()))

    if raw.empty:
        return _empty

    if "labels" not in raw.columns or COUNTRY_COL not in raw.columns:
        return _empty

    # Build token → ISO label map for this BU
    token_label: dict[str, str] = {}
    for rule in rules:
        for tok in rule.countries_filter:
            token_label[tok] = rule.country_labels.get(tok, tok)
    all_tokens = set(token_label)

    # ── Filter to baseline (big_regr labels) ──────────────────────────────────
    # Device is TYPE-driven, matching the automated set (rules_engine):
    #   • an "API"-type case → a single "API" row (no desktop/mobile dimension);
    #   • any other type → Desktop/Mobile from the big_regr label(s), as before.
    # A case still needs a big_regr label to enter the baseline at all.
    _types = (raw["type_label"] if "type_label" in raw.columns
              else pd.Series([None] * len(raw), index=raw.index))

    _devs = (raw["device"] if "device" in raw.columns
             else pd.Series([None] * len(raw), index=raw.index))

    def _dev_for(labels, type_label, device_field) -> list[str]:
        if not isinstance(labels, list):
            return []
        if member_label is None:
            if not (_LABEL_DESKTOP in labels or _LABEL_MOBILE in labels):
                return []                              # not in the baseline
        elif members.isdisjoint(labels):
            return []
        if str(type_label).strip().upper() == "API":
            return ["API"]
        if member_label is None:
            # The regression baseline: the big_regr labels name the devices.
            return ((["Desktop"] if _LABEL_DESKTOP in labels else []) +
                    (["Mobile"]  if _LABEL_MOBILE  in labels else []))
        # A sanity baseline: its label is device-blind, so the Device field decides.
        dev = str(device_field or "").strip()
        if dev == "Both":
            return ["Desktop", "Mobile"]
        return [dev] if dev in ("Desktop", "Mobile") else ["Unspecified"]

    # Positional selection, then ONE copy of the survivors: copying the whole
    # frame and slicing it afterwards paid for every case in the BU and left the
    # masks below working over a fragmented index, which cost more than the
    # filter saved.
    label_devs = [_dev_for(ls, t, d)
                  for ls, t, d in zip(raw["labels"], _types, _devs)]
    keep = [i for i, d in enumerate(label_devs) if d]
    if not keep:
        return _empty
    raw = raw.iloc[keep].copy().reset_index(drop=True)
    raw["_label_devs"] = [label_devs[i] for i in keep]

    # ── Status classification, on the baseline ONLY ──────────────────────────
    # Deliberately AFTER the membership filter.  It used to run over every case
    # in the BU and then throw most of the work away: measured at 48ms for a
    # baseline that produced zero rows, and 85ms where one case in four
    # qualified.  Across 11 BUs and two baselines that is over a second of a
    # cold start spent on cases nobody counts.
    #
    # A combined mask first, so non-TestIM rules (Java, etc.) reading a single
    # status field still classify correctly; TestIM cases are re-classified per
    # device after expansion (see below).
    status_cols = _read_status_cols(raw, rules)
    na_mask      = pd.Series(False, index=raw.index)
    tbu_mask     = pd.Series(False, index=raw.index)
    inprog_mask  = pd.Series(False, index=raw.index)
    backlog_mask = pd.Series(False, index=raw.index)
    # A device's own TestIM field speaks for THAT device only.  Its N/A used to
    # enter the case-wide mask below, so "Testim Desktop = Automation not
    # applicable" made the MOBILE row N/A as well — even with the Mobile field
    # empty and the generic status reading "Ready to be automated" (TPS
    # C4556257, found reconciling against a TestRail export in 2026-09).  An N/A
    # written for one device is a decision about that device; the device pass
    # further down applies it to its own row, and the other row is left to the
    # fields that actually describe it.
    #
    # Deliberately N/A only.  The same inheritance exists for Backlog, but
    # removing it would turn those rows Unknown rather than correct them, and
    # "To be updated" is read from ANY field by design.  Both left as they are.
    device_cols = set(_DEVICE_STATUS_COL.values())
    # A case labelled `playwright` is decided by the generic field alone: its
    # TestIM device fields are the old framework's, and no longer speak for it
    # (Matteo, 2026-11-02: "con la label playwright si torna con il campo
    # generico").  For every other case a filled TestIM field decides its device's
    # row over the generic one — including over an N/A written by hand, because a
    # test not automatable before may be automatable with TestIM.  The classification
    # reads these values; "is a script there" (`_tool_automated`) reads the raw ones.
    is_pw = _has_label(raw, PLAYWRIGHT_LABEL)
    raw["_is_pw"] = is_pw          # travels with the rows through the expansion below
    vals = {col: (raw[col].mask(is_pw) if col in device_cols else raw[col])
            for col in status_cols}
    for col in status_cols:
        s      = vals[col]
        is_tbu = _is_to_update(s)
        # Like N/A, "in progress" written on one device's field is about THAT
        # device: it does not make the other device's row in progress (the device
        # pass below applies it to its own).  For the other device it is still a
        # status that is not automated, so it counts as backlog, as it always did.
        is_ip  = (_is_in_progress(s) if col not in device_cols
                  else pd.Series(False, index=raw.index))
        if col not in device_cols:
            na_mask  |= s.isin(_STATUS_NA)
        tbu_mask     |= is_tbu
        inprog_mask  |= is_ip
        # Backlog excludes the auto / N/A / to-be-updated / in-progress values.
        backlog_mask |= (s.notna() & ~s.isin(_STATUS_AUTO | _STATUS_NA) & (s != "")
                         & ~is_tbu & ~is_ip)

    # Later wins.  In progress beats To be updated: a test whose script is being
    # redone is in progress, not merely stale (Matteo, 2026-11-02, "per ora").
    raw["_cat_base"] = "unknown"
    raw.loc[backlog_mask,  "_cat_base"] = "backlog"
    raw.loc[tbu_mask,       "_cat_base"] = "to_be_updated"
    raw.loc[inprog_mask,    "_cat_base"] = "in_progress"
    raw.loc[na_mask,        "_cat_base"] = "not_applicable"

    # Does ANY of THIS BU's tool status fields say a script already exists?
    #
    # A different question from "is this row automated", and the gap between the
    # two is not hypothetical: a row is automated only once the rules engine can
    # attribute it to a country, and each tool takes its countries from its OWN
    # field (TestIM from "Testim Country Coverage", not from `multi_countries`).
    # When that field is empty the rule never matches, the case looks automated
    # NOWHERE, and every one of its rows fell into Backlog — 57 rows over 28
    # cases on ICI alone, all carrying "Automated UAT" on Testim Desktop.
    #
    # Backlog means "write a script from scratch"; Partially Automated means
    # "extend one that exists".  A case whose tool field says Automated has one,
    # wherever it runs — so it belongs in the second, and telling a QA lead
    # otherwise sends them to write something already written.
    #
    # Restricted to `status_cols` for the same reason the classification is:
    # another BU's field must never speak for this one's rows.
    #
    # And only on the cases a rule reading that field admits: a field read by a
    # label-gated rule — Playwright on the generic "Automation Status" — speaks
    # only for cases carrying the label, the gate the rules engine applies to
    # the automated set.  Without it a generic "Automated" left on a case with
    # no `playwright` label made rows "partially automated" (nine Trekpleister
    # cases, 2026-10-13).
    have = raw["labels"].map(
        lambda ls: {str(x).strip().lower() for x in ls} if isinstance(ls, list) else set())
    auto_mask = pd.Series(False, index=raw.index)
    for col in status_cols:
        gates = _label_gates(rules, col)
        admitted = have.map(lambda h, gates=gates: any(g <= h for g in gates))
        auto_mask |= raw[col].isin(_STATUS_AUTO) & admitted
    raw["_tool_automated"] = auto_mask

    # ── Country expansion ─────────────────────────────────────────────────────
    if all_tokens:
        # Conditional tokens (e.g. ICI's LU only for Highest priority) are
        # dropped per-row BEFORE the BU-token match — same rule as the
        # automated set, so baseline and automation stay consistent.
        prios = (raw["priority_label"] if "priority_label" in raw.columns
                 else pd.Series([None] * len(raw), index=raw.index))
        raw["_countries"] = [
            list({
                token_label[t]
                for t in filter_conditional_tokens(
                    mc if isinstance(mc, list) else [], prio)
                if t in all_tokens
            })
            for mc, prio in zip(raw[COUNTRY_COL], prios)
        ]
        raw = raw[raw["_countries"].map(len) > 0]
    else:
        raw["_countries"] = raw.apply(lambda _: ["__ALL__"], axis=1)

    if raw.empty:
        return _empty

    raw = raw.explode("_countries").rename(columns={"_countries": "country_label"})

    # ── Device expansion from labels ──────────────────────────────────────────
    raw = raw.explode("_label_devs").rename(columns={"_label_devs": "device_exp"})

    # ── Device-specific re-classification (TestIM) ───────────────────────────
    # Problem 1: a case with Desktop="Ready" + Mobile="N/A" gets combined na_mask=True
    # → _cat_base="not_applicable" for BOTH device rows, wrongly excluding it from
    # the Desktop backlog.
    # Problem 2: a Java case with Automation Status="Not automated" but TestIM field
    # empty would be reset to "unknown" and lost from backlog.
    # Fix: re-classify a device row using its TestIM-specific status field ONLY when
    # that field is actually populated.  If empty (default / never set), keep the
    # initial classification based on combined status fields (which captures Java).
    # "To be updated" in the generic field means the case WAS automated and needs
    # maintenance: a Testim "Not automated" / "Ready to be automated" on a device does
    # not turn that row into Backlog (Matteo, 2026-11-06, IPXL C6095571).  Testim
    # In progress and N/A on the device still decide it, as ever.
    generic_tbu = pd.Series(False, index=raw.index)
    for col in status_cols:
        if col not in device_cols:
            generic_tbu |= _is_to_update(raw[col])
    for dev, scol in _DEVICE_STATUS_COL.items():
        # `status_cols` is already restricted to this BU's fields; going around
        # it here would let the device path reintroduce another BU's verdict.
        if scol not in status_cols:
            continue
        dev_mask = raw["device_exp"] == dev
        if not dev_mask.any():
            continue
        # Read again from the expanded rows (their index repeats after the explode,
        # so the pre-expansion `vals` no longer lines up with them).
        col_vals = raw[scol].mask(raw["_is_pw"])
        has_value = col_vals.notna() & (col_vals != "")
        is_tbu    = _is_to_update(col_vals)
        is_ip     = _is_in_progress(col_vals)
        # Only reclassify rows where the device-specific TestIM field has a value
        # (a `playwright` case has none here: see `vals`).
        raw.loc[dev_mask & has_value & col_vals.isin(_STATUS_NA), "_cat_base"] = "not_applicable"
        raw.loc[
            dev_mask
            & has_value
            & ~col_vals.isin(_STATUS_AUTO | _STATUS_NA)
            & ~is_tbu & ~is_ip & ~generic_tbu,
            "_cat_base",
        ] = "backlog"
        raw.loc[dev_mask & is_tbu, "_cat_base"] = "to_be_updated"
        raw.loc[dev_mask & is_ip, "_cat_base"] = "in_progress"

    # A Testim status that says "not taken in charge yet" (Not automated, Ready to be
    # automated…) on ONE device speaks for the case when the other device's Testim
    # field says nothing: the row that is N/A only because the generic field says so
    # is Backlog too (Matteo, 2026-11-04, The Perfume Shop: generic N/A + Testim
    # Desktop "Not automated" gave Desktop Backlog and Mobile N/A — 6 cases, one
    # case in two categories).  A field that DOES speak for its device — N/A,
    # Automated, In progress, To be updated — keeps it, and a `playwright` case is
    # left to the generic field alone, as everywhere.
    device_cols_here = {d: c for d, c in _DEVICE_STATUS_COL.items() if c in status_cols}
    if len(device_cols_here) == 2:
        said = {}
        not_taken = {}
        for dev, scol in device_cols_here.items():
            v = raw[scol].mask(raw["_is_pw"])
            said[dev] = v.notna() & (v != "")
            not_taken[dev] = (said[dev] & ~v.isin(_STATUS_AUTO | _STATUS_NA)
                              & ~_is_to_update(v) & ~_is_in_progress(v))
        for dev, other in (("Desktop", "Mobile"), ("Mobile", "Desktop")):
            raw.loc[(raw["device_exp"] == dev) & (raw["_cat_base"] == "not_applicable")
                    & ~said[dev] & not_taken[other], "_cat_base"] = "backlog"

    # ── Dedup on (case_id, country_label, device) ─────────────────────────────
    return (
        raw[["case_id", "country_label", "device_exp", "_cat_base",
             "_tool_automated"]]
        .drop_duplicates(subset=["case_id", "country_label", "device_exp"])
        .rename(columns={"device_exp": "device"})
        .reset_index(drop=True)
    )


def _expand_mapp_baseline(raw: pd.DataFrame, rules: list) -> pd.DataFrame:
    """Mobile-App baseline expansion.

    Different from the website baseline:
      * membership = Priority in {High, Highest} (no big_regr label): High is
        the No Regression run, Highest the Smoke;
      * rows       = case × platform (iOS AND Android) × market of the BU
        (`MAPP_MARKETS`), the QA team's unit — Matteo, 2026-10-06.  Until then
        a case was one row per OS in the "MAPP Automation Operating System"
        field and the BU's name as its only country; only two BUs filled that
        field, so their cases counted twice and everyone else's once;
      * status     = the standard "Automation Status" field, case-level, so
        every row of a case takes the case's category — automated included,
        decided here rather than by matching the automated set, whose rows
        still carry the OS field and the BU name.
    """
    _empty = pd.DataFrame(columns=["case_id", "country_label", "device",
                                   "_cat_base", "_tool_automated"])
    if raw.empty or "priority_label" not in raw.columns:
        return _empty

    bu = rules[0].bu if rules else "Mobile App"

    prio = raw["priority_label"].astype(str).str.strip().str.lower()
    raw = raw[prio.isin(_MAPP_PRIORITIES)]
    if raw.empty:
        return _empty

    # Status classification — same masks as the website baseline; for MAPP only
    # "Automation Status" is populated, so they reduce to that single field.
    status_cols = _read_status_cols(raw, rules)
    na_mask      = pd.Series(False, index=raw.index)
    tbu_mask     = pd.Series(False, index=raw.index)
    inprog_mask  = pd.Series(False, index=raw.index)
    backlog_mask = pd.Series(False, index=raw.index)
    for col in status_cols:
        s      = raw[col]
        is_tbu = _is_to_update(s)
        is_ip  = _is_in_progress(s)
        na_mask      |= s.isin(_STATUS_NA)
        tbu_mask     |= is_tbu
        inprog_mask  |= is_ip
        backlog_mask |= (s.notna() & ~s.isin(_STATUS_AUTO | _STATUS_NA) & (s != "")
                         & ~is_tbu & ~is_ip)

    # The automated statuses are the rule's own (`AUTOMATED_VALUES`), so this is
    # exactly what the automated set decides for these cases.
    auto_mask = pd.Series(False, index=raw.index)
    for col in status_cols:
        auto_mask |= raw[col].isin(_STATUS_AUTO)

    raw = raw.copy()
    raw["_cat_base"] = "unknown"
    raw.loc[auto_mask,     "_cat_base"] = "automated"
    raw.loc[backlog_mask, "_cat_base"] = "backlog"
    raw.loc[tbu_mask,      "_cat_base"] = "to_be_updated"
    raw.loc[inprog_mask,   "_cat_base"] = "in_progress"
    raw.loc[na_mask,       "_cat_base"] = "not_applicable"
    raw["_tool_automated"] = auto_mask

    grid = pd.DataFrame([(m, p) for m in MAPP_MARKETS.get(bu, (bu,)) for p in MAPP_PLATFORMS],
                        columns=["country_label", "device"])
    return (
        raw[["case_id", "_cat_base", "_tool_automated"]]
        .drop_duplicates(subset="case_id")
        .merge(grid, how="cross")
        [["case_id", "country_label", "device", "_cat_base", "_tool_automated"]]
        .reset_index(drop=True)
    )


def _classify_expanded(expanded: pd.DataFrame, auto: pd.DataFrame) -> pd.DataFrame:
    """Add 'category' column — 'automated' overrides _cat_base where applicable.

    Uses a vectorised merge instead of a row-by-row apply, so it's O(n log n)
    regardless of DataFrame size.
    """
    expanded = expanded.copy()
    expanded["category"] = expanded["_cat_base"]

    # An EMPTY `auto` used to return here.  It cannot any more: a BU whose
    # automation is invisible to the rules engine — every tool status filled,
    # every tool country field empty — produces exactly that, and it is the
    # case the Backlog/Partially split below now has to handle.
    if not auto.empty:
        auto_keys = (
            auto[["case_id", "country_label", "device"]]
            .drop_duplicates()
            .assign(case_id=lambda d: d["case_id"].astype(int))
            .assign(_auto=True)
        )
        expanded["case_id"] = expanded["case_id"].astype(int)
        merged = expanded.merge(auto_keys, on=["case_id", "country_label", "device"], how="left")
        is_auto = merged["_auto"].fillna(False).to_numpy()

        # ── "To be updated" beats "Automated" ────────────────────────────────
        # The two answer different questions and are written by different
        # people: the tool fields (Testim, KV SPR, Playwright…) say
        # whether a script exists, and the manual QAs write "To be updated"
        # when the test itself has changed.  A script that no longer matches
        # its test is work to do, not coverage — so the flag wins, whichever
        # field carries it.
        #
        # The row is still REMEMBERED as automated (`_automated_row`) so To
        # Update can say how much of it is maintenance of an existing script
        # rather than automation to write from scratch.
        expanded["_automated_row"] = is_auto
        expanded.loc[is_auto & (expanded["_cat_base"] != "to_be_updated"),
                     "category"] = "automated"

    # ── Rows of a case that IS automated somewhere ───────────────────────────
    # A test automated for NL but not BE used to land in the backlog with the
    # same weight as a test nobody has ever automated — and the QA leads read
    # those as two different jobs: extend an existing script vs write a new one.
    # "Backlog" therefore means "no automation anywhere"; the rest becomes
    # "partially_automated".  Both stay OUT of Automated, so Coverage is
    # untouched, and Total still equals the sum of the categories.
    #
    # UNKNOWN rows of such a case belong here too.  The status field is
    # case-level while country coverage is per-country, so when a case is
    # automated in 3 of its 5 countries the other 2 have no status of their own
    # to read: the case-level field says "Automated", which is not a backlog
    # value, and the row falls through to unknown.  Those rows are not a
    # mystery — the case is automated, just not there — which is exactly what
    # Partially Automated means.  Unknown is left to mean what it should: the
    # case is automated NOWHERE and no status explains why.
    auto_cases = set(expanded.loc[expanded["category"] == "automated", "case_id"])
    # A case can carry proof that a script exists WITHOUT producing a single
    # automated row: the tool's status field says "Automated UAT" while the
    # tool's own country field is empty, so the rules engine never attributed it
    # to a country and never matched the case at all.  Those rows are not
    # "write a script from scratch" — the script is written, it just isn't
    # pointed at this country yet — so they belong here with the rest of the
    # partial coverage.  `_expand_baseline` computes the flag from THIS BU's
    # status fields only.  Guarded: several tests (and any caller building a
    # frame by hand) pass an `expanded` without the column.
    if "_tool_automated" in expanded.columns:
        auto_cases |= set(
            expanded.loc[expanded["_tool_automated"].fillna(False), "case_id"])
    if auto_cases:
        expanded.loc[
            expanded["category"].isin(["backlog", "unknown"])
            & expanded["case_id"].isin(auto_cases),
            "category",
        ] = "partially_automated"
    return expanded


# ── stats ─────────────────────────────────────────────────────────────────────
# The three framework tiles, oldest to newest: (key in `_stats`, name shown).
_FRAMEWORK_TILES = (("java", "Java"), ("testim", "TestIM"),
                    ("playwright", "Playwright"))
# Rule framework → tile.  `mobile_app` has none: its rows split by platform.
_FRAMEWORK_OF = {"java": "Java", "testim_desktop": "TestIM",
                 "testim_mobile": "TestIM", "playwright": "Playwright"}


def _row_frameworks(expanded: pd.DataFrame,
                    auto: pd.DataFrame | None) -> pd.Series:
    """The framework tile each AUTOMATED baseline row counts for — "Java",
    "TestIM" or "Playwright" — and "" for every other row.

    The ONE implementation: the framework tiles count it and their downloads
    filter on it, so a tile and its file cannot disagree.
    `rules_engine._apply_framework_precedence` has already given every
    (case, country, device) a single framework, the newest; should two ever
    meet here, the newest still wins rather than the row counting twice.
    """
    out = pd.Series("", index=expanded.index, dtype=object)
    if (expanded.empty or auto is None or auto.empty
            or "framework" not in auto.columns):
        return out
    keys = ["case_id", "country_label", "device"]
    newest = {name: i for i, (_key, name) in enumerate(reversed(_FRAMEWORK_TILES))}
    fw = auto[keys + ["framework"]].copy()
    fw["case_id"] = fw["case_id"].astype(int)
    fw["_fw"] = fw["framework"].map(_FRAMEWORK_OF)
    fw = (fw.dropna(subset=["_fw"])
            .assign(_rank=lambda d: d["_fw"].map(newest))
            .sort_values("_rank", kind="stable")
            .drop_duplicates(keys))
    rows = expanded[keys].copy()
    rows["case_id"] = rows["case_id"].astype(int)
    found = rows.merge(fw[keys + ["_fw"]], on=keys, how="left")["_fw"].to_numpy()
    automated = expanded["category"].eq("automated").to_numpy()
    out[:] = [f if a and isinstance(f, str) else ""
              for f, a in zip(found, automated)]
    return out


def _stats(expanded: pd.DataFrame, auto: pd.DataFrame) -> dict:
    """Expanded row counts, unique case counts, and framework breakdown."""
    cats   = expanded["category"].value_counts()
    n_auto = int(cats.get("automated",      0))
    n_back = int(cats.get("backlog",         0))
    n_part = int(cats.get("partially_automated", 0))
    n_tbu  = int(cats.get("to_be_updated",   0))
    # Of those, the ones a script already covers: maintenance, not new work.
    tbu_auto = 0
    if "_automated_row" in expanded.columns:
        tbu_auto = int((expanded["category"].eq("to_be_updated")
                        & expanded["_automated_row"].fillna(False)).sum())
    n_na   = int(cats.get("not_applicable",  0))
    n_unk  = int(cats.get("unknown",         0))
    n_ip   = int(cats.get("in_progress",     0))
    total  = len(expanded)

    def _u(cat: str) -> int:
        return int(expanded[expanded["category"] == cat]["case_id"].nunique())

    u_total = int(expanded["case_id"].nunique())
    u_auto  = _u("automated")
    u_back  = _u("backlog")
    u_tbu   = _u("to_be_updated")
    u_na    = _u("not_applicable")
    u_ip    = _u("in_progress")

    # Framework breakdown: one framework per automated row, from the same
    # function the framework tiles' downloads filter on (`_row_frameworks`).
    counts_fw = {"java": (0, 0), "testim": (0, 0), "playwright": (0, 0)}
    if not auto.empty and n_auto > 0:
        fw = _row_frameworks(expanded, auto)
        for key, name in _FRAMEWORK_TILES:
            on = fw.eq(name)
            counts_fw[key] = (int(on.sum()),
                              int(expanded.loc[on, "case_id"].astype(int).nunique()))
    n_java, u_java             = counts_fw["java"]
    n_testim, u_testim         = counts_fw["testim"]
    n_playwright, u_playwright = counts_fw["playwright"]

    # "To be updated" stays inside the automatable/scoped denominators (it was
    # previously part of Backlog), so Coverage % and N/A % are unchanged.
    # `automatable` keeps its meaning — everything that could still be
    # automated — so splitting the backlog leaves both ratios untouched.
    # In progress is automatable too — work started, not yet done — so taking it
    # out of the Backlog moves no ratio.
    automatable = n_auto + n_back + n_part + n_tbu + n_ip
    scoped      = n_auto + n_back + n_part + n_tbu + n_ip + n_na
    ex_partial  = total - n_part

    # Mobile-App breakdown: MAPP has no Java/Testim — its meaningful split is the
    # OS, which the baseline rows already carry as the device.
    autos    = expanded[expanded["category"] == "automated"]
    n_ios     = int((autos["device"] == "iOS").sum())
    n_android = int((autos["device"] == "Android").sum())

    return {
        "total":           total,    "u_total":   u_total,
        "automated":       n_auto,   "u_auto":    u_auto,
        "java":            n_java,   "u_java":    u_java,
        "testim":          n_testim, "u_testim":  u_testim,
        "playwright":      n_playwright, "u_playwright": u_playwright,
        "ios":             n_ios,    "android":   n_android,
        "backlog":         n_back,   "u_back":    u_back,
        "in_progress":     n_ip,     "u_ip":      u_ip,
        "partially_automated": n_part, "u_part":  _u("partially_automated"),
        "to_be_updated":   n_tbu,    "u_tbu":     u_tbu,
        "tbu_automated":   tbu_auto,
        "not_applicable":  n_na,     "u_na":      u_na,
        "unknown":         n_unk,    "u_unk":     _u("unknown"),
        "cov_total":       n_auto / total        * 100 if total        else 0.0,
        "cov_automatable": n_auto / automatable  * 100 if automatable  else 0.0,
        # Coverage with the partial gaps taken out of the baseline: a test
        # automated for NL but not BE is not held against the BU for BE.  The
        # Backlog still counts in full — a test nobody ever automated is real
        # missing coverage, not a gap in an existing script.
        "cov_ex_partial":  n_auto / ex_partial   * 100 if ex_partial   else 0.0,
        "na_pct":          n_na   / scoped        * 100 if scoped       else 0.0,
    }


# ── summary table ─────────────────────────────────────────────────────────────
# The flavours of outstanding work, stacked into one column.  Order is
# deliberate: never automated, then being automated, then automated-but-stale,
# then automated elsewhere — increasing proximity to being covered.
_STACK_COLS = ["Backlog", "In Progress", "To be Updated", "Partially Automated"]
_STACK_LABELS = {"Partially Automated": "Partially", "In Progress": "In progress"}

# The Automated cell is its total with one line per framework under it, the way
# Outstanding stacks its categories: three columns that all answer "automated with
# what" cost more width than their numbers needed, and a reader had to add them up
# to see they were the total.  An icon, not the name; the header carries the legend.
# Order is the migration's: oldest first.  The emoji selector keeps ☕ and ⚡ from
# turning into plain text glyphs where the font has both.
_FRAMEWORK_ICONS = {"Java": "☕️", "TestIM": "⚡️", "Playwright": "🎭",
                    "iOS": "🍎", "Android": "🤖"}

_AUTO_SLIM_COLS = ["case_id", "country_label", "device", "framework"]


_SCOPE_DISPLAY = {"next_gen": "Next Gen", "mobile_app": "Mobile App"}


def _summary_row(bu: str, scope: str, s: dict) -> dict:
    """One row of the All-BU table, from `_stats`.  The one place that maps the
    figures to columns: three loaders each had a copy of it."""
    # Framework columns are scope-specific: Java/Testim are website concepts, so for
    # Mobile App we show the OS split, and for Next Gen nothing — BrowserStack does
    # not say the framework — instead of always-zero columns (a column that always
    # reads 0 is a label that lies).
    breakdown = {
        "mobile_app": {"iOS": s["ios"], "Android": s["android"]},
        "next_gen": {},
    }.get(scope, {"Java": s["java"], "TestIM": s["testim"], "Playwright": s["playwright"]})
    return {
        "BU": bu, "Scope": _SCOPE_DISPLAY.get(scope, "Website"),
        "Total": s["total"], "Automated": s["automated"], **breakdown,
        "Backlog": s["backlog"], "In Progress": s["in_progress"],
        "Partially Automated": s["partially_automated"],
        "To be Updated": s["to_be_updated"],
        "Not Applicable": s["not_applicable"], "Unknown": s["unknown"],
        "Coverage %": round(s["cov_total"], 1),
        # Next Gen has no partial gaps (a test is of one Business Unit) and a service can
        # be finished with a third of its tests Not Applicable: 66.9% alone would read as
        # work to do where there is none.
        **({"Coverage vs Automatable %": round(s["cov_automatable"], 1)} if scope == "next_gen"
           else {"Coverage excl. Partially %": round(s["cov_ex_partial"], 1)}),
    }


def _build_summary(
    scope_data: dict[str, tuple],
    pairs: list[tuple[str, str]],
    member_label: str | None = None,
) -> tuple[pd.DataFrame, dict[tuple[str, str], pd.DataFrame],
           dict[tuple[str, str], pd.DataFrame]]:
    """Build the summary table plus the per-(BU, scope) frames the detail view needs.

    *scope_data* maps scope → (raw, auto, rules) already filtered to that scope.
    *pairs* is the list of (bu, scope) to include.  Mobile-App scope uses the
    priority-based `_expand_mapp_baseline`; every other scope uses the label-
    based `_expand_baseline`.

    Returns (summary, expanded_by_bu, auto_by_bu):
      - expanded_by_bu: classified (case × country × device) baseline rows per BU
      - auto_by_bu:     the BU's automated rows slimmed to the 4 columns `_stats`
                        uses — kept small so the cached payload copies fast.
    """
    expanded_by_bu: dict[tuple[str, str], pd.DataFrame] = {}
    auto_by_bu:     dict[tuple[str, str], pd.DataFrame] = {}

    rows = []
    for bu, scope in pairs:
        if scope not in scope_data:
            continue
        raw_all, auto_all, rules_all = scope_data[scope]
        raw, auto, rules = _filter_bu(raw_all, auto_all, rules_all, bu)
        if raw.empty:
            continue
        if member_label is not None and scope != "mobile_app":
            # A sanity baseline: Testim counts only where production sanity
            # runs in it (`_sanity_rules`).
            auto = _sanity_automated(auto, raw, rules, bu)
            rules = _sanity_rules(rules, bu)
        expanded = (_expand_mapp_baseline(raw, rules) if scope == "mobile_app"
                    else _expand_baseline(raw, rules, member_label=member_label))
        if expanded.empty:
            continue
        expanded = _classify_expanded(expanded, auto)
        expanded_by_bu[(bu, scope)] = expanded
        auto_by_bu[(bu, scope)] = (
            auto[_AUTO_SLIM_COLS].copy() if not auto.empty
            else pd.DataFrame(columns=_AUTO_SLIM_COLS)
        )
        rows.append(_summary_row(bu, scope, _stats(expanded, auto)))
    return pd.DataFrame(rows), expanded_by_bu, auto_by_bu


@computed_cache(show_spinner=False)
def _backlog_data() -> tuple[pd.DataFrame, dict[tuple[str, str], pd.DataFrame],
                             dict[tuple[str, str], pd.DataFrame]]:
    """The heavy Website baseline pipeline (expand + classify + stats), computed
    ONCE per data refresh (TTL matches `evaluate_rules`) and shared by the
    Backlog tab (summary + detail view) and Dexter's coverage brief.

    Without this cache the whole pandas pipeline re-ran on EVERY widget
    interaction inside the fragment (BU selectbox, pivot multiselects) — the
    main source of Backlog-tab interaction lag."""
    raw, auto, rules = _load_scope("website")
    if raw.empty:
        return pd.DataFrame(), {}, {}
    return _build_summary({"website": (raw, auto, rules)}, _scoped_bus())


def _nextgen_data(by_service: bool = False) -> tuple[
        pd.DataFrame, dict[tuple[str, str], pd.DataFrame], dict[tuple[str, str], pd.DataFrame]]:
    """Next Gen in the shape every other loader returns, so that the table, the
    window, the pivot and the static export need no version of their own.  It is
    cheap (under a thousand rows): only what it reads is cached.  *by_service* gives the
    same rows one service per row instead of one Business Unit."""
    if by_service:
        frames = nextgen_bs.rows_by_service()
    else:
        by_bu = nextgen_bs.rows_by_bu()
        frames = {b: by_bu[b] for b in global_filter.bus_for_scope("next_gen") if b in by_bu}
    empty = pd.DataFrame(columns=_AUTO_SLIM_COLS)
    return (pd.DataFrame([_summary_row(n, "next_gen", _stats(f, empty))
                          for n, f in frames.items()]),
            {(n, "next_gen"): f for n, f in frames.items()}, {})


def _carries_label(raw: pd.DataFrame, label: str) -> bool:
    """Does any case in *raw* carry *label*?  One vectorised pass over a frame
    that is already in memory — cheap enough to gate a whole pipeline on."""
    if raw.empty or "labels" not in raw.columns:
        return False
    return bool(raw["labels"].map(
        lambda ls: isinstance(ls, list) and label in ls).any())


# ── runs ─────────────────────────────────────────────────────────────────────
# The three populations are RUNS — which is how the spreadsheet this dashboard
# replaces already names them ("Full regression run", "Release regression run",
# "Prod Sanity run").  One control picks one, and the whole tab reports on it:
# summary table, tiles, coverage, frameworks and pivot.  Stacking them instead
# meant a reader met three sets of "Total / Automated / Backlog" on one page,
# and the page grew a section every time the business gained a run.
RUN_BIG   = "Big No-Regression"
RUN_SMALL = "Small No-Regression"
RUN_SMOKE = "Smoke"
RUN_PS    = "Production Sanity"
RUN_EXT   = "Extended Production Sanity"
RUNS = [RUN_BIG, RUN_SMALL, RUN_SMOKE, RUN_PS, RUN_EXT]

# The icons the Coverage views wear (coverage_tab._VIEW_*): a run and its coverage
# view are one population, and a reader who moves from one tab to the other should
# see it.  Display only — the run's name is its key everywhere else.
_RUN_ICONS = {RUN_BIG: "📋", RUN_SMALL: "📑", RUN_SMOKE: "🔥",
              RUN_PS: "🚀", RUN_EXT: "🧩"}

# One sentence per run, shown under the picker.  Switching run changes every
# number on the page, and what each one MEANS had nowhere else to live once the
# tile tooltips went.
_RUN_MEANING = {
    RUN_BIG:   "Every case labelled `big_regr_desktop` or `big_regr_mobile`.",
    RUN_SMALL: "The subset also ticked `small_nr` — the Release run.",
    RUN_SMOKE: "The subset with priority Highest.",
    RUN_PS:    "Cases labelled `prod_sanity`, counted separately from the "
               "regression baseline.",
    RUN_EXT:   "Cases labelled `ext_prod_sanity`: tests that were missing for "
               "production incidents, automated for production.",
}

# The runs each scope defines.  The Mobile App baseline is priority-based and
# its sanity runs were never built (`_prod_sanity_data` covers the Website
# only), so picking Production Sanity there showed the WEBSITE
# BUs' rows under a Mobile App heading — seen live on 2026-11-10.  A run that
# can only show another scope's numbers is not offered.
#
# Next Gen has its plan alone, under the baseline's key: it is not a run to choose, and
# its name is never on the page.
_RUNS_BY_SCOPE = {"mobile_app": [RUN_BIG, RUN_SMALL, RUN_SMOKE], "next_gen": [RUN_BIG]}

# The Mobile App's baseline is not the big_regr labels, so the sentence under
# the picker must not say it is.
_RUN_MEANING_MAPP = {
    RUN_BIG:   "Every case with priority High or Highest, on iOS and Android in "
               "each market of the BU.",
    RUN_SMOKE: "The subset with priority Highest.",
}
_RUN_MEANING_NEXT_GEN = {
    RUN_BIG:   f"Every test of plan {nextgen_bs.PLAN} in BrowserStack, one per Business Unit: "
               f"automated once it has Passed there, also stubbed or with an issue.",
}
_MEANING_BY_SCOPE = {"mobile_app": _RUN_MEANING_MAPP, "next_gen": _RUN_MEANING_NEXT_GEN}


def runs_for(scope: str) -> list[str]:
    """The runs offered under *scope*."""
    return _RUNS_BY_SCOPE.get(scope, RUNS)


def _run_meaning(run: str, scope: str) -> str:
    """What *run* is, said in *scope*'s terms."""
    return _MEANING_BY_SCOPE.get(scope, {}).get(run) or _RUN_MEANING.get(run, "")


# The subset runs' members are cached for the day like the data they come
# from (cleared with it by ↻ and the daily rollover).  Uncached, every render
# of the run read `_load_scope` — and a cache_data hit is a full deserialised
# COPY of every case of the scope, only to keep a few hundred IDs.  Opening
# the runs one after another stacked those copies; the app restarted right
# after a sequence like that on 2026-10-02.
@computed_cache(show_spinner=False)
def _small_nr_cases(scope: str) -> set[int]:
    """Case IDs carrying the `small_nr` checkbox.

    A SUBSET marker: every case carrying it is already in the big_regr
    baseline, so this never adds rows — it only narrows the ones already there.

    A failure raises, here and in `_smoke_cases`.  Both used to answer with an
    empty set, which the cache then kept until the next morning: one refused
    request and the page said "no case has priority Highest in TestRail" all day.
    """
    raw, _auto, _rules = _load_scope(scope)
    if raw.empty or "small_nr" not in raw.columns:
        return set()
    return set(raw.loc[raw["small_nr"].fillna(False), "case_id"].astype(int))


@computed_cache(show_spinner=False)
def _smoke_cases(scope: str) -> set[int]:
    """Case IDs with priority Highest: Smoke is the regression baseline's
    Highest cases (Matteo, 2026-10-02) — a SUBSET, like Small NR.  "Highest"
    is matched the way the Overview's Smoke Suite matches it."""
    raw, _auto, _rules = _load_scope(scope)
    if raw.empty or "priority_label" not in raw.columns:
        return set()
    highest = raw["priority_label"].fillna("").astype(str).str.lower().str.contains("highest")
    return set(raw.loc[highest, "case_id"].astype(int))


# The runs that are a subset of the regression baseline, and who is in them.
_SUBSET_RUNS = {RUN_SMALL: _small_nr_cases, RUN_SMOKE: _smoke_cases}


def _run_data(run: str, scope: str):
    """(summary, expanded_by_bu, auto_by_bu) for the selected run.

    Small NR and Smoke filter the regression payload instead of expanding a
    second time: a subset shares every row with the baseline, so a second
    expansion could only produce the same rows more slowly — or, worse,
    differently.
    """
    if scope == "next_gen":
        return _nextgen_data()
    if run == RUN_PS:
        return _prod_sanity_data()
    if run == RUN_EXT:
        return _ext_prod_sanity_data()
    loader = _mapp_backlog_data if scope == "mobile_app" else _backlog_data
    summary, expanded_by_bu, auto_by_bu = loader()
    members = _SUBSET_RUNS.get(run)
    if members is None:
        return summary, expanded_by_bu, auto_by_bu

    ids = members(scope)
    if not ids:
        return pd.DataFrame(), {}, {}
    small = {k: e[e["case_id"].astype(int).isin(ids)]
             for k, e in expanded_by_bu.items()}
    rows = []
    for (bu, sc), exp in small.items():
        if exp.empty:
            continue
        rows.append(_summary_row(bu, sc, _stats(exp, auto_by_bu.get(
            (bu, sc), pd.DataFrame(columns=_AUTO_SLIM_COLS)))))
    return pd.DataFrame(rows), small, auto_by_bu


@computed_cache(show_spinner=False)
def _prod_sanity_data() -> tuple[pd.DataFrame, dict[tuple[str, str], pd.DataFrame],
                                 dict[tuple[str, str], pd.DataFrame]]:
    """The Production Sanity baseline, kept SEPARATE from `_backlog_data`.

    An independent population that may overlap the regression one: a case with
    both labels is counted in both, so nothing here can move a regression
    number.  Returns empty frames until a case actually carries the label,
    which is what lets every Production Sanity surface hide itself.
    """
    raw, auto, rules = _load_scope("website")
    if raw.empty or not _carries_label(raw, _LABEL_PROD_SANITY):
        # No case carries the label yet: skip the whole pipeline rather than run
        # an 11-BU expansion that can only produce empty frames.
        return pd.DataFrame(), {}, {}
    return _build_summary({"website": (raw, auto, rules)}, _scoped_bus(),
                          member_label=_LABEL_PROD_SANITY)


_SUMMARY_COLUMNS = ["BU", "Scope", "Total", "Automated", "Java", "TestIM", "Playwright",
                    "Backlog", "In Progress", "Partially Automated", "To be Updated",
                    "Not Applicable",
                    "Unknown", "Coverage %", "Coverage excl. Partially %"]


def _with_every_bu(summary: pd.DataFrame) -> pd.DataFrame:
    """The summary with a zero row for every BU it lacks: a BU with no case in
    the run stays on screen with 0 instead of disappearing."""
    present = (set(zip(summary["BU"], summary["Scope"])) if not summary.empty else set())
    zeros = [{**dict.fromkeys(_SUMMARY_COLUMNS, 0), "BU": bu,
              "Scope": _SCOPE_DISPLAY.get(sc, "Website"),
              "Coverage %": 0.0, "Coverage excl. Partially %": 0.0}
             for bu, sc in _scoped_bus()
             if (bu, _SCOPE_DISPLAY.get(sc, "Website")) not in present]
    if not zeros:
        return summary
    order = {(bu, _SCOPE_DISPLAY.get(sc, "Website")): i for i, (bu, sc) in enumerate(_scoped_bus())}
    full = pd.concat([summary, pd.DataFrame(zeros)], ignore_index=True).fillna(0)
    return (full.assign(_o=[order.get(k, len(order)) for k in zip(full["BU"], full["Scope"])])
            .sort_values("_o", kind="stable").drop(columns="_o").reset_index(drop=True))


@computed_cache(show_spinner=False)
def _ext_prod_sanity_data() -> tuple[pd.DataFrame, dict[tuple[str, str], pd.DataFrame],
                                     dict[tuple[str, str], pd.DataFrame]]:
    """The Extended Production Sanity baseline: cases labelled
    `ext_prod_sanity`, built exactly like Production Sanity (and as separate
    from the other runs), from the suites already downloaded.  Unlike it,
    every BU is listed, with 0 where none of its cases carries the label."""
    raw, auto, rules = _load_scope("website")
    summary, expanded_by_bu, auto_by_bu = (
        _build_summary({"website": (raw, auto, rules)}, _scoped_bus(),
                       member_label=_LABEL_EXT_PROD_SANITY)
        if not raw.empty and _carries_label(raw, _LABEL_EXT_PROD_SANITY)
        else (pd.DataFrame(columns=_SUMMARY_COLUMNS), {}, {}))
    return _with_every_bu(summary), expanded_by_bu, auto_by_bu


@computed_cache(show_spinner=False)
def _mapp_backlog_data() -> tuple[pd.DataFrame, dict[tuple[str, str], pd.DataFrame],
                                  dict[tuple[str, str], pd.DataFrame]]:
    """The Mobile-App baseline pipeline, kept SEPARATE from `_backlog_data` so the
    Website's numbers (All-BU table, Dexter) stay untouched.  Loaded lazily — mobile_app is deferred from the start-up warm-up,
    so this only fetches when the user actually opens the Mobile App scope.
    Rows are case × platform × market since 2026-10-06 (`_expand_mapp_baseline`);
    Streamlit keys this cache on THIS function's source, so a change to the
    expansion needs a change here too, or yesterday's rows are served."""
    raw, auto, rules = _load_scope("mobile_app")
    if raw.empty:
        return pd.DataFrame(), {}, {}
    return _build_summary(
        {"mobile_app": (raw, auto, rules)},
        [(bu, "mobile_app") for bu in MOBILE_APP_BUS],
    )


# ── detail view ───────────────────────────────────────────────────────────────
def _backlog_health(backlog: int, total: int) -> tuple[float, bool]:
    """(the Backlog as a % of the baseline Total, whether it is over the agreed
    share).  Judged on the figure as it is SHOWN, one decimal: Superdrug's 70 of
    2,322 is 3.0146%, and a "3.0%" in red beside a "3% is healthy" rule is a
    dashboard contradicting itself (seen live, 2026-12-21)."""
    pct = round(backlog / total * 100, 1) if total else 0.0
    return pct, pct > BACKLOG_OK_PCT


def _backlog_badge_html(backlog: int, total: int) -> str:
    """Inline green/red health pill: Backlog as a % of the baseline Total."""
    pct, over = _backlog_health(backlog, total)
    color = health_ink(COLORS["danger"] if over else COLORS["success"])
    bg    = "#FCE7E7" if over else "#E6F6EC"
    arrow = "▲" if over else "▼"
    return (
        f"<span class='pill' style='background:{bg};color:{color}' "
        f"title='Backlog is {pct:.1f}% of the baseline Total "
        f"(threshold {BACKLOG_OK_PCT:.0f}%).'>{arrow} {pct:.1f}%</span>"
    )


def _framework_cards(s: dict) -> list[tuple[str, int, int]]:
    """(label, rows, cases) for the frameworks that actually carry rows.

    A card reading 0 is a label that lies: Watsons Turkey is 100% TestIM, so a "Java 0"
    card next to it was pure noise, and the same holds for Playwright until the
    migration produces its first labelled case.  Mobile App, whose rows carry the
    `mobile_app` framework, gets an empty list — the caller then drops the whole
    section instead of showing a row of zeros.
    """
    return [(name, n, u) for name, n, u in (
        ("Java",       s["java"],       s["u_java"]),
        ("TestIM",     s["testim"],     s["u_testim"]),
        ("Playwright", s["playwright"], s["u_playwright"]),
    ) if n]


def _stat_card(col, label: str, n: int, u: int, *,
               badge_html: str = "") -> None:
    """Thin alias — the card itself lives in styles.stat_card, shared with the
    Leakage tab so the cards look the same everywhere."""
    stat_card(col, label, n, u, badge_html=badge_html)


def _baseline_pivot(expanded: pd.DataFrame, key_prefix: str) -> None:
    """Interactive pivot over the full regression baseline (all categories)."""
    section_title("Pivot")
    if expanded.empty:
        return

    # Build display DataFrame
    disp = expanded[["case_id", "country_label", "device", "category"]].copy()
    disp["Country"]  = disp["country_label"].map(lambda c: COUNTRY_NAMES.get(c, c))
    disp["Device"]   = disp["device"]
    for column, dimension in (("bu", "Business Unit"), ("service", "Service")):
        if column in expanded.columns:
            disp[dimension] = expanded[column]
    disp["Category"] = disp["category"].map({
        "automated":      "Automated",
        "backlog":              "Backlog",
        "in_progress":          "In Progress",
        "partially_automated":  "Partially Automated",
        "to_be_updated":  "To be Updated",
        "not_applicable": "Not Applicable",
        "unknown":        "Unknown",
    }).fillna("Other")

    # A device every row shares is not a dimension (Next Gen is all API), nor is a country
    # no row has; a service's rows are of several Business Units and a Business Unit's of
    # several services, and that is the first thing to ask of either.
    available = [d for d in ("Business Unit", "Service", "Country") if d in disp.columns
                 and (d != "Country" or disp[d].astype(str).ne("").any())] + (
        ["Device"] if disp["Device"].nunique() > 1 else [])

    if len(available) == 1:                 # one way to cut it: nothing to pick
        row_sel, col_sel = available, []
    else:
        c1, c2 = st.columns(2)
        row_sel = c1.multiselect(
            "Rows", available, default=available[:1], key=f"{key_prefix}_bl_rows"
        )
        remaining = [d for d in available if d not in row_sel]
        # Business Unit × Country is mostly empty: offered, not opened with.
        col_sel = c2.multiselect(
            "Columns", remaining, key=f"{key_prefix}_bl_cols",
            default=[d for d in remaining if d == "Device"]
        )

    if not row_sel:
        st.caption("Select at least one row dimension.")
        return

    col_dims = col_sel + ["Category"]

    try:
        pv = pd.pivot_table(
            disp,
            values="case_id",
            index=row_sel,
            columns=col_dims,
            aggfunc="count",
            fill_value=0,
            margins=True,
            margins_name="Total",
        )
        st.dataframe(pv, width="stretch")
    except Exception as exc:
        st.error(f"Pivot error: {exc}")


# The tiles that offer an export, as (category, label).  Nothing in the
# render reads this list — the tiles are built from `_stats` — so it is the
# CONTRACT the tests hold the tiles to: every entry here must be a category the
# classifier can produce and `_csv_writer` can serialise.  Add a tile, add it
# here, or the export tests stop covering it.
_EXPORT_CATEGORIES = [
    ("total",               "Total"),
    ("automated",           "Automated"),
    ("backlog",             "Backlog"),
    ("in_progress",         "In Progress"),
    ("partially_automated", "Partially Automated"),
    ("to_be_updated",       "To be Updated"),
    ("not_applicable",      "Not Applicable"),
    ("unknown",             "Unknown"),
]


_CATEGORY_LABELS = {
    "total": "Total", "automated": "Automated", "backlog": "Backlog",
    "in_progress": "In Progress",
    "partially_automated": "Partially Automated", "to_be_updated": "To be Updated",
    "not_applicable": "Not Applicable", "unknown": "Unknown",
}


def _deciding_field(case: dict, device: str, category: str,
                    allowed: list[str] | None = None) -> tuple[str, str]:
    """Which TestRail field decided this row, and with what value.

    Mirrors `_expand_baseline`: a device row is judged by its own TestIM field
    when that field is populated, otherwise by whichever status field carries a
    verdict.  The answer must match the row's category — reporting "Automated
    UAT" next to a row that is NOT automated (because that automation covers a
    different country) would make the export lie about its own numbers.
    """
    if category == "partially_automated":
        return ("Country / device coverage",
                "Automated on another country or device, not on this one")
    if not case:
        return ("—", "—")

    def _val(col):
        v = case.get(col)
        return v.strip() if isinstance(v, str) and v.strip() else None

    def _fits(v: str) -> bool:
        if category == "automated":
            return v in _STATUS_AUTO
        if category == "not_applicable":
            return v in _STATUS_NA
        if category == "to_be_updated":
            return v.strip().lower() in _STATUS_TO_UPDATE
        if category == "in_progress":
            return v.strip().lower() in _STATUS_IN_PROGRESS
        if category == "backlog":
            return (v not in _STATUS_AUTO and v not in _STATUS_NA
                    and v.strip().lower() not in _STATUS_TO_UPDATE
                    and v.strip().lower() not in _STATUS_IN_PROGRESS)
        return True                        # "total" export: any verdict will do

    # Only the fields this BU is decided by.  Naming any other one would
    # report a verdict that took no part in the classification — which is how a
    # Perfume Shop row came out "decided by Automation Status SD".
    pool = (allowed if allowed is not None
            else [c for c in case if c.startswith("status_")])
    dev_col = _DEVICE_STATUS_COL.get(device)
    dev_col = dev_col if dev_col in pool else None
    ordered = ([dev_col] if dev_col else []) + [c for c in pool if c != dev_col]
    # The device's own field first, then the rest — the classifier's order.
    for col in ordered:
        if col and (v := _val(col)) and _fits(v):
            return (col[len("status_"):], v)
    for col in ordered:                    # fall back to any populated field
        if col and (v := _val(col)):
            return (col[len("status_"):], v)
    return ("—", "not set")


def _evidence_frame(expanded: pd.DataFrame, scope: str,
                    bu: str = "", auto: pd.DataFrame | None = None,
                    sanity: bool = False) -> pd.DataFrame:
    """Every baseline row with the TestRail evidence behind its classification.

    Built ONCE per BU (see `_tile_evidence`): the per-case metadata join, the
    dict build and the deciding-field pass are the expensive part, and doing
    them per tile cost ~460ms on every rerun of the tab.

    Given the automated rows (*auto*), each automated row also names the
    framework tile it counts for — the column the framework downloads filter
    on, and the one a lead reconciling "Java 200" needs to see.

    *sanity*: the rows of a sanity baseline, decided by `_sanity_rules` —
    "Decided By" then never names a field that baseline does not read.
    """
    if expanded is None or expanded.empty:
        return pd.DataFrame()

    # The TestIM country field belongs here, and its absence was the single
    # biggest blind spot in this export.  A row is automated only once a rule
    # can attribute it to a country, and TestIM reads its OWN field —
    # "Testim Country Coverage" — while the export showed only `multi_countries` (which no TestIM
    # rule reads).  So the one field that decided the row was the one field nobody
    # could see: reviewing ICI, sixty-six cases read "Automated UAT" next to a
    # Backlog verdict and the export offered nothing to explain it.
    base_cols = ["case_id", "title", "url", "section_path", "priority_label",
                 "type_label", "device", "automation_tool", "labels",
                 "multi_countries", "testim_country_coverage"]
    # A failure raises (see `_tile_evidence`): rows without the fields they were
    # decided by would be a file that explains nothing, cached for the day.
    raw, _auto, _rules = _load_scope(scope)         # cache hit, no TestRail call
    cols = ([c for c in base_cols if c in raw.columns]
            + [c for c in raw.columns if c.startswith("status_")])
    # This BU's cases only.  Every case of the scope used to become a dict here,
    # 46,860 of them to explain the 2,000 of one BU: nine tenths of what the first
    # click on a BU waited for (measured 2026-12-21).
    wanted = set(expanded["case_id"].astype(int))
    meta = raw.loc[raw["case_id"].astype(int).isin(wanted), cols]
    meta = meta.drop_duplicates("case_id").copy()
    meta["case_id"] = meta["case_id"].astype(int)
    meta_by_case = (meta.set_index("case_id")[[c for c in cols if c.startswith("status_")]]
                    .to_dict("index"))
    # `device` here is the TestRail field, not the expanded row's device.
    meta = meta.rename(columns={"device": "device_field"})

    out = expanded[["case_id", "country_label", "device", "category"]].copy()
    out["Framework"] = _row_frameworks(expanded, auto).to_numpy()
    out["case_id"] = out["case_id"].astype(int)
    out["_cat"] = out["category"]
    if not meta.empty:
        out = out.merge(meta, on="case_id", how="left")

    out.insert(0, "Case ID", "C" + out["case_id"].astype(str))
    rules_bu = [r for r in ALL_RULES if r.bu == bu and r.scope == scope]
    if sanity:
        rules_bu = _sanity_rules(rules_bu, bu)
    allowed = ([f"status_{r.status_field_label}" for r in rules_bu]
               if bu else None)
    decided = [_deciding_field(meta_by_case.get(cid, {}), dev, cat, allowed)
               for cid, dev, cat in zip(out["case_id"], out["device"],
                                        out["_cat"])]
    out["category"]       = out["category"].map(_CATEGORY_LABELS).fillna(out["category"])
    out["Decided By"]     = [d[0] for d in decided]
    out["Deciding Value"] = [d[1] for d in decided]

    out = out.rename(columns={"title": "Title", "country_label": "Country",
                              "device": "Device", "category": "Category",
                              "section_path": "Section", "url": "TestRail Link",
                              "priority_label": "Priority", "type_label": "Type",
                              "automation_tool": "Automation Tool"})
    out = out.rename(columns={c: c[len("status_"):]
                              for c in out.columns if c.startswith("status_")})
    # Country fields carry the tokens of EVERY BU sharing the suite, so a Drogas
    # row showed "LV, WTR" and read as if it counted for Watsons Turkey.
    # The counts never did — a case with no token of this BU is dropped before
    # expansion — but a column that says otherwise is worse than no column.
    # Split it: what counted for this BU, and what belongs to the others.
    bu_tokens = {t for r in ALL_RULES
                 if r.bu == bu and r.scope == scope for t in r.countries_filter}

    def _split(v, prio) -> tuple[str, str]:
        toks = [str(t) for t in v] if isinstance(v, list) else []
        # Conditional tokens are dropped here for the same reason the baseline
        # drops them: ICI's LU counts only on Highest, so on a High case it
        # produces NO row.  Naming it under "Countries counted for this BU"
        # made the column contradict the rows beside it — three countries
        # listed, two rows exported — and someone reconciling the export by
        # hand has no way to see which of the three went missing.  The column
        # says "counted"; it must list only what was.
        mine = [t for t in filter_conditional_tokens(toks, prio)
                if t in bu_tokens]
        # Only the BUs of this dashboard: a code nobody here can look up is noise.
        other = [t for t in toks if t in ALL_COUNTRY_TOKENS and t not in bu_tokens]
        return ", ".join(mine), ", ".join(other)

    if "multi_countries" in out.columns and bu_tokens:
        # `priority_label` has already been renamed to "Priority" above.
        prios = (out["Priority"] if "Priority" in out.columns
                 else pd.Series([None] * len(out), index=out.index))
        split = [_split(v, p) for v, p in zip(out["multi_countries"], prios)]
        out["multi_countries"] = [m for m, _ in split]
        other = [o for _, o in split]
        if any(other):
            out["Other BUs on this case"] = other
    _TOOL_COUNTRY = {"testim_country_coverage": "Testim Country Coverage"}
    for col in ("labels", "multi_countries", *_TOOL_COUNTRY):
        if col in out.columns:
            out[col] = out[col].map(
                lambda v: ", ".join(v) if isinstance(v, list) else (v or ""))
    # A tool this BU does not use leaves its column empty on every single row,
    # and an always-empty column is a label that lies about what was checked —
    # so it is dropped rather than shipped blank.  These are shown RAW and
    # named exactly as TestRail names them: unlike "Countries counted for this
    # BU" they make no claim about counting, they are the field, and a QA lead
    # reconciling against TestRail needs them to match it character for
    # character.
    out = out.drop(columns=[c for c in (*_TOOL_COUNTRY, "Framework")
                            if c in out.columns and not out[c].any()])
    out = out.rename(columns={"labels": "Labels",
                              "multi_countries": "Countries counted for this BU",
                              "device_field": "Device (TestRail field)",
                              **_TOOL_COUNTRY})

    lead = ["Case ID", "Title", "Country", "Device", "Category", "Framework",
            "Decided By", "Deciding Value"]
    tail = ["Section", "TestRail Link"]
    middle = [c for c in out.columns
              if c not in lead + tail + ["case_id", "_cat"]]
    keep = ([c for c in lead if c in out.columns] + sorted(middle)
            + [c for c in tail if c in out.columns])
    return out[keep + ["_cat"]].sort_values(
        ["Category", "Case ID", "Country", "Device"])


def _rows_for_category(evidence: pd.DataFrame, category: str) -> pd.DataFrame:
    """The rows behind one tile, from an already-built evidence frame — the
    whole frame for "total".

    The ONE implementation of the tile filter.  The download used to carry its
    own inline copy while the tests exercised this one, so the tests could pass
    against a filter the export never ran.
    """
    if evidence.empty:
        return evidence.drop(columns=["_cat"], errors="ignore")
    sub = evidence if category == "total" else evidence[evidence["_cat"] == category]
    return sub.drop(columns=["_cat"])


def _rows_for_framework(evidence: pd.DataFrame, framework: str) -> pd.DataFrame:
    """The rows behind one framework tile ("Java", "TestIM", "Playwright"),
    from an evidence frame built with the automated rows (see
    `_evidence_frame`)."""
    if evidence.empty or "Framework" not in evidence.columns:
        return evidence.iloc[0:0].drop(columns=["_cat"], errors="ignore")
    return evidence[evidence["Framework"] == framework].drop(columns=["_cat"])


def _category_rows(expanded: pd.DataFrame, category: str,
                   scope: str) -> pd.DataFrame:
    """The rows behind one tile, straight from an expanded baseline."""
    return _rows_for_category(_evidence_frame(expanded, scope), category)


def _tile_evidence(bu: str, scope: str, run: str = RUN_BIG) -> pd.DataFrame:
    """The evidence behind a BU's tiles, or an empty frame when it cannot be
    built — the tiles then show their numbers without a download, on this run
    only, because the failure is not what gets cached.

    The arguments always reach the cache as three positional ones.  Streamlit
    builds its key from the arguments as they are PASSED: `(bu, scope)` and
    `(bu, scope, "Big No-Regression")` were two entries, so the background
    pre-build filled one and every click asked for the other.  Measured live on
    2026-12-21: 4.9 s to open a BU for the first time, 1.1 s after that.
    """
    try:
        if scope == "next_gen":
            return _nextgen_evidence(bu, nextgen_bs.read_at())
        return _build_tile_evidence(bu, scope, run)
    except Exception:
        logger.exception("Tile evidence unavailable for %s (%s)", bu, scope)
        return pd.DataFrame()


@computed_cache(show_spinner=False)
def _build_tile_evidence(bu: str, scope: str, run: str) -> pd.DataFrame:
    """The frame behind `_tile_evidence`, built once per BU, run and refresh.

    Only the FRAME is cached.  Turning it into CSV bytes is left to the download
    button's deferred callable (see `_csv_writer`), so a category nobody clicks
    never costs a serialisation — and we stop holding six ready-made CSVs per
    BU in memory for six hours, which on a 5,800-row BU is megabytes of files
    that may never be downloaded.

    The frame build itself stays cached because it is the expensive half
    (~460ms with ICI-sized data: the per-case metadata join, the dict build and
    the deciding-field pass).  Keyed like the rest of the data caches, so ↻
    clears it alongside the numbers.

    The rows are the RUN's — the same frame its tiles count.  (Until
    2026-10-01 they were always the regression rows: a Production Sanity or
    Small No-Regression tile downloaded the Big No-Regression rows.)  Keyed
    on this source like every cached function: changed with the Mobile App
    rows on 2026-10-06 so the files follow the new counts at once.
    """
    _summary, expanded_by_bu, auto_by_bu = _run_data(run, scope)
    return _evidence_frame(expanded_by_bu.get((bu, scope)), scope, bu,
                           auto=auto_by_bu.get((bu, scope)),
                           sanity=run in (RUN_PS, RUN_EXT) and scope != "mobile_app")


@computed_cache(show_spinner=False)
def _nextgen_evidence(name: str, read_at: float) -> pd.DataFrame:
    """The frame behind a tile of Next Gen, for a Business Unit or a service.  *read_at*
    makes one entry per reading: this source is read again on its own (`forget`)."""
    found = nextgen_bs.evidence(name)
    return found if found.empty else found.assign(
        Category=found["_cat"].map(_CATEGORY_LABELS))[
            ["Case ID", "Title", "Business Unit", "Service", "Category",
             *(c for c in found.columns if c not in (
                 "Case ID", "Title", "Business Unit", "Service"))]
        ].sort_values(["Category", "Service", "Business Unit", "Case ID"])


# What each category means in TestRail terms.  Written from the same constants
# the classifier uses, so the recipe cannot drift from the numbers it explains.
_STATUS_PREDICATE = {
    "total":               "any value, including empty",
    "automated":           "one of: {auto}",
    "backlog":             "set, and NOT one of: {auto} / {na} / To be updated / In progress",
    "partially_automated": "set, and NOT one of: {auto} / {na} / To be updated / In progress",
    "to_be_updated":       "To be updated",
    "in_progress":         "In progress",
    "not_applicable":      "{na}",
    "unknown":             "empty, or a value none of this BU's rules can use",
}

# The parts of a category TestRail's filters cannot express.  Naming them is the
# point: a lead who filters and gets a different count needs to know which of
# these explains the gap, not to be told the dashboard is right.
_NOT_EXPRESSIBLE = {
    "total": [],
    "automated": [
        "A row is automated per (case × country × device).  TestRail returns "
        "CASES, so a case automated for NL but not BE is returned whole here "
        "and counted once there.",
        "\"To be updated\" wins over Automated on this dashboard: a case whose "
        "test has changed is NOT counted as automated even where a script "
        "exists.  A TestRail filter on the automated values still returns it.",
    ],
    "backlog": [
        "Backlog here means the case is automated NOWHERE.  A case automated "
        "on another country or device is Partially Automated instead — "
        "TestRail cannot tell the two apart, so its filter returns both.",
    ],
    "partially_automated": [
        "This category exists only against the computed automated set: the "
        "case IS automated on some other country/device.  No TestRail filter "
        "can express it — use the Rows sheet to identify the cases.",
    ],
    "to_be_updated": [
        "The flag is read from ANY status field, and it beats Automated, so "
        "some of these rows also carry an automated value elsewhere.",
    ],
    "not_applicable": [],
    "unknown": [
        "No status explains these rows and the case is automated nowhere.  The "
        "reason for each one is in Data quality, under Unknown baseline rows.",
    ],
}


def _run_membership(scope: str, run: str) -> list[dict]:
    """Recipe lines for the cases a run takes and how a case becomes rows.

    Every run used to be described as the regression one, so a Production
    Sanity download told whoever reproduced it to filter on the big_regr
    labels — the wrong cases, and the wrong devices (2026-10-20).
    """
    if scope == "mobile_app":
        out = [{"Field": "Priority",
                "Filter": "Highest" if run == RUN_SMOKE else "High or Highest"},
               {"Field": "Rows", "Filter": "every case counts on iOS AND Android, "
                                           "in every market of the BU"}]
    else:
        if run in (RUN_PS, RUN_EXT):
            label = _LABEL_PROD_SANITY if run == RUN_PS else _LABEL_EXT_PROD_SANITY
            out = [{"Field": "Labels", "Filter": f"contains {label}"}]
            device = ("the TestRail Device field: Desktop = 1 row, Mobile = 1 row, "
                      "Both = 2 rows (Desktop + Mobile)")
        else:
            out = [{"Field": "Labels",
                    "Filter": f"contains {_LABEL_DESKTOP} and/or {_LABEL_MOBILE}"}]
            device = (f"from the labels: {_LABEL_DESKTOP} = Desktop row, "
                      f"{_LABEL_MOBILE} = Mobile row")
        out.append({"Field": "Device", "Filter": device})
        if run == RUN_SMOKE:
            out.append({"Field": "Priority", "Filter": "Highest"})
    if run == RUN_SMALL:
        out.append({"Field": SMALL_NR_FIELDS[0], "Filter": "ticked"})
    return out


# Which rules can put a row on each framework tile.  Playwright comes from the
# `playwright` label, whichever field made the row automated.
_TILE_RULE_FRAMEWORKS = {"Java": {"java"},
                         "TestIM": {"testim_desktop", "testim_mobile"}}


def _framework_lines(framework: str) -> list[dict]:
    """What puts a row on a framework tile, beyond its status field."""
    pw = "playwright"
    label = ({"Field": "Labels", "Filter": f"contains {pw}"} if framework == "Playwright"
             else {"Field": "Labels", "Filter": f"does NOT contain {pw}"})
    return [label, {
        "Field": "Framework",
        "Filter": "each row counts for ONE framework, the newest that covers "
                  "it: Playwright, then TestIM, then Java.  A case automated "
                  "on Testim AND on another status field is counted under "
                  "TestIM only; TestRail returns it under both filters.",
    }]


def _filter_recipe(bu: str, scope: str, category: str,
                   n_rows: int, n_cases: int,
                   run: str = RUN_BIG,
                   framework: str | None = None) -> pd.DataFrame:
    """How to pull the same subset out of TestRail, generated from the rules —
    for the run the tile belongs to, and for one framework tile when
    *framework* is given.

    Reproducing a number by hand is how a QA lead checks it, and every time
    somebody has tried this week the two counts differed for a reason nobody
    could see.  The recipe states the filters AND what TestRail cannot express,
    so a mismatch points at its cause instead of at the dashboard.
    """
    if scope == "next_gen":
        return _nextgen_recipe(bu, category, n_rows, n_cases)
    rules = [r for r in ALL_RULES if r.bu == bu and r.scope == scope]
    if run in (RUN_PS, RUN_EXT) and scope != "mobile_app":
        rules = _sanity_rules(rules, bu)
    if not rules:
        return pd.DataFrame()
    auto_vals = ", ".join(sorted({v for r in rules for v in r.automated_values}))
    na_vals   = ", ".join(sorted(_STATUS_NA))

    rows: list[dict] = [
        {"Field": "Business Unit",  "Filter": bu},
        {"Field": "Suite ID",       "Filter": ", ".join(
            str(x) for x in sorted({r.suite_id for r in rules}))},
        {"Field": "Deprecated",     "Filter": "No"},
        *_run_membership(scope, run),
    ]
    if framework:
        rows += _framework_lines(framework)
        keep = _TILE_RULE_FRAMEWORKS.get(framework)
        if keep is not None:
            rules = [r for r in rules if r.framework in keep]
    types = sorted({t for r in rules for t in r.type_filter})
    rows.append({"Field": "Type",
                 "Filter": ", ".join(types) if types else "any"})

    pred = _STATUS_PREDICATE.get(category, "")
    for r in rules:
        gate = getattr(r, "labels_filter", [])
        rows.append({
            "Field": f"{r.status_field_label}  ({r.framework})",
            "Filter": pred.format(auto=auto_vals, na=na_vals)
                      # Without this the reader would filter on the status alone
                      # and pull in every legacy case sharing that field.
                      + (f"   AND label: {', '.join(gate)}" if gate else ""),
        })
        fb = getattr(r, "country_fallback_field_label", None)
        rows.append({
            "Field": f"{r.country_field_label}  (for {r.framework})",
            "Filter": ("one of: " + ", ".join(r.countries_filter)
                       if r.countries_filter else "any")
                      # Without this a lead filtering on the coverage field
                      # alone misses the cases counted through the fallback,
                      # and the two counts differ for no visible reason.
                      + (f"   — or, if empty, {fb} one of the same "
                         f"(only when {fb} names no other BU's country)"
                         if fb and r.countries_filter else ""),
        })
    if any("IPXL LU" in r.countries_filter for r in rules):
        rows.append({"Field": "Conditional country",
                     "Filter": "IPXL LU counts only on Priority = Highest"})

    try:
        base = tr.TestRailCredentials.from_secrets().base_url.rstrip("/")
        for sid in sorted({r.suite_id for r in rules}):
            rows.append({"Field": f"Open suite {sid}",
                         "Filter": f"{base}/index.php?/suites/view/{sid}"})
    except Exception:                                                   # noqa: BLE001
        # A convenience row; the recipe is complete without it.
        logger.exception("Filter recipe: suite links unavailable")

    rows += [
        {"Field": "", "Filter": ""},
        {"Field": "EXPECTED", "Filter": f"{n_rows:,} rows over {n_cases:,} cases"},
        {"Field": "Why they differ",
         "Filter": "the dashboard counts case × country × device; TestRail "
                   "counts cases"},
    ]
    for note in _NOT_EXPRESSIBLE.get(category, []):
        rows.append({"Field": "Not expressible in TestRail", "Filter": note})
    return pd.DataFrame(rows)


# What a category is in the plan: the results that put a test in it.
_PLAN_RESULTS = {
    "total": "any", "automated": "Passed, Passed (stubbed) or Passed with issue",
    "not_applicable": "Not Applicable",
    "backlog": "anything but Passed, Passed (stubbed), Passed with issue and Not Applicable",
}


def _nextgen_recipe(bu: str, category: str, n_rows: int, n_cases: int) -> pd.DataFrame:
    """`_filter_recipe` for Next Gen: the same tests, found in BrowserStack."""
    mine = nextgen_bs.counted()
    service = nextgen_bs.is_service(bu)
    mine = mine[mine["service" if service else "bu"] == bu].drop_duplicates("run")
    again = nextgen_bs.repeated()
    again = again[again["run"].isin(mine["run"])
                  & (again["category"].eq(category) | (category == "total"))]
    return pd.DataFrame([
        {"Field": "Service" if service else "Business Unit", "Filter": bu},
        {"Field": "Test plan", "Filter": nextgen_bs.PLAN},
        *({"Field": f"Run {run}", "Filter": f"{name}: {url}" if url else name}
          for run, name, url in zip(mine["run"], mine["run_name"], mine["run_url"], strict=True)),
        {"Field": "Result of the test in the run", "Filter": _PLAN_RESULTS.get(category, "")},
        {"Field": "", "Filter": ""},
        {"Field": "EXPECTED", "Filter": f"{n_rows:,} tests over {n_cases:,} cases"},
        *([{"Field": "Shown there and not counted here",
            "Filter": f"{len(again):,} of the {nextgen_bs.REFERENCE}, counted in the run of "
                      f"their service: {', '.join(again['case_id'])}"}] if len(again) else []),
        {"Field": "Careful", "Filter": "the Automation Status of the case is not what decides: "
                                       "it is one for every Business Unit, and often older"},
    ])


def _csv_writer(evidence: pd.DataFrame, category: str,
                bu: str = "", scope: str = "", run: str = RUN_BIG,
                framework: str | None = None):
    """A deferred payload for `st.download_button`: Streamlit runs it only when
    the button is actually clicked (`data` accepts a callable since 1.36).

    Two sheets.  "Rows" is the data behind the number; "TestRail filters" is how
    to pull the same subset by hand, plus what TestRail cannot express — because
    the way anyone checks a number is by trying to reproduce it, and a bare list
    of rows does not survive that conversation.

    The frame is CAPTURED in the closure rather than looked up when the click
    arrives.  The callable runs outside the script run, where a `st.cache_data`
    lookup is not guaranteed to hit — and a miss there would re-run the whole
    11-BU pipeline as the response to a download click.
    """
    def _build() -> bytes:
        sub = (_rows_for_framework(evidence, framework) if framework
               else _rows_for_category(evidence, category))
        n_cases = (sub["Case ID"].nunique() if "Case ID" in sub.columns
                   else len(sub))
        recipe = _filter_recipe(bu, scope, category, len(sub), n_cases,
                                run=run, framework=framework)
        if recipe.empty:
            return sub.to_csv(index=False).encode("utf-8")
        try:
            import io
            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="openpyxl") as xl:
                sub.to_excel(xl, sheet_name="Rows", index=False)
                recipe.to_excel(xl, index=False, sheet_name="In BrowserStack"
                                if scope == "next_gen" else "TestRail filters")
            return buf.getvalue()
        except Exception:                                               # noqa: BLE001
            # No Excel engine on the host: the rows are the point, the format
            # is not worth an exception in front of someone who just clicked.
            return sub.to_csv(index=False).encode("utf-8")
    return _build


def _save_context(cfg: automation_save.Config) -> str:
    """"MD per release cycle, as of 2026-09" — whatever of the two is set."""
    return ", ".join(p for p in (cfg.unit, f"as of {cfg.as_of}" if cfg.as_of else "")
                     if p)


def _automated_by_device(expanded: pd.DataFrame | None) -> dict[str, int]:
    """Automated configurations per device, for the Automation save split:
    Desktop, and Mobile for every other row (a Mobile App baseline's iOS and
    Android rows are all mobile).  Only the devices the BU has rows on."""
    if expanded is None or expanded.empty or "device" not in expanded.columns:
        return {}
    desktop = expanded["device"].eq("Desktop")
    automated = expanded["category"].eq("automated")
    return {name: int((mask & automated).sum())
            for name, mask in (("Desktop", desktop), ("Mobile", ~desktop)) if mask.any()}


def _summary_saves(display: pd.DataFrame, scope: str,
                   expanded_by_bu: dict[tuple[str, str], pd.DataFrame] | None = None,
                   ) -> tuple[dict[str, automation_save.Saving | None], str]:
    """The All-BU table's Automation save column: one figure per row, from the
    same Total / Automated / Backlog the row shows, so the two can never drift,
    split by device from the BU's classified rows."""
    saves: dict[str, automation_save.Saving | None] = {}
    unit = ""
    for _, r in display.iterrows():
        bu = str(r["BU"])
        cfg = automation_save.config_for(bu, scope)
        unit = unit or cfg.unit
        saves[bu] = (
            None if cfg.coefficient is None
            else automation_save.compute(
                cfg.coefficient, int(r["Automated"]),
                int(r["Backlog"]) + int(r.get("In Progress", 0) or 0), int(r["Total"]),
                _automated_by_device((expanded_by_bu or {}).get((bu, scope)))))
    return saves, unit


def _panel_html(title: str, note: str, figure: str, unit: str,
                facts: list[tuple[str, str]], bar: str = "", color: str = "") -> str:
    """One headline figure with the ones that qualify it under it.  The coverage
    and the Automation save were two lines of bold text and 11px code chips: the
    figure this window is opened for was the smallest thing in it."""
    items = "".join(f"<div><dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd></div>"
                    for k, v in facts)
    return (
        f"<section class='panel'><h4>{html.escape(title)}"
        + (f"<small>{html.escape(note)}</small>" if note else "")
        + f"</h4><p class='panel-figure'><b{f' style=color:{color}' if color else ''}>"
          f"{html.escape(figure)}</b>"
        + (f"<span>{html.escape(unit)}</span>" if unit else "")
        + f"</p>{bar}<dl>{items}</dl></section>")


def _coverage_panel_html(s: dict) -> str:
    """The BU's coverage over the WHOLE baseline, against the target, and the two
    other readings of it, each under its full name so that neither can be quoted as
    "the coverage"."""
    if s["total"] and s["not_applicable"] == s["total"]:
        # As in the table: a red 0.0% would report as missing what nobody can do.
        return _panel_html("Coverage", "", "Nothing to automate", "",
                           [("Not Applicable", f"{s['na_pct']:.1f}%")])
    cov = s["cov_total"]
    _dot, color = coverage_health(cov)
    facts = [("Coverage vs Automatable", f"{s['cov_automatable']:.1f}%")]
    # Only where there ARE partial gaps — everywhere else it repeats Coverage to
    # the decimal, and a duplicated number reads as a broken one.
    if s["partially_automated"]:
        facts.append(("Coverage excluding Partially Automated",
                      f"{s['cov_ex_partial']:.1f}%"))
    facts.append(("Not Applicable", f"{s['na_pct']:.1f}%"))
    bar = (f"<div class='panel-bar'><div class='cov-track'><div class='cov-fill' "
           f"style='width:{min(cov, 100):.1f}%;background:{color}'></div></div>"
           f"<i style='left:{COVERAGE_TARGET:.0f}%' title='{COVERAGE_TARGET:.0f}% target'>"
           f"</i></div>")
    return _panel_html("Coverage", f"target {COVERAGE_TARGET:.0f}%", f"{cov:.1f}%",
                       f"{s['automated']:,} of {s['total']:,} rows", facts, bar,
                       health_ink(color))


def _automation_save_html(bu: str, scope: str, s: dict,
                          expanded: pd.DataFrame | None = None) -> str:
    """The manual effort automation saves per release cycle, and what the
    backlog would add (see `src/automation_save.py`)."""
    cfg = automation_save.config_for(bu, scope)
    if cfg.coefficient is None:
        return (f"<section class='panel panel-empty'><h4>Automation save</h4>"
                f"<p>No coefficient configured for {html.escape(bu)} yet.</p></section>")
    sv = automation_save.compute(cfg.coefficient, s["automated"],
                                 s["backlog"] + s.get("in_progress", 0),
                                 s["total"], _automated_by_device(expanded))
    f = automation_save.fmt
    noun = "configuration" if sv.backlog == 1 else "configurations"
    facts = [(d, f(v)) for d, v in sv.by_device] if len(sv.by_device) > 1 else []
    facts += [
        (f"Backlog would add ({sv.backlog:,} {noun})", f"+{f(sv.backlog_gain)}"),
        # Said out loud: a reader must not take the shared default for a figure
        # measured on this BU.
        ("Per configuration" + (" (default)" if cfg.is_default else ""),
         automation_save.fmt_coefficient(sv.coefficient)),
    ]
    return _panel_html("Automation save", _save_context(cfg), f(sv.saved),
                       f"of {f(sv.effort)} manual effort for all tests", facts)


def _tile_file_name(bu: str, run: str, label: str) -> str:
    """"Drogas_Production_Sanity_TestIM.xlsx": the run is in the name, so the
    same tile downloaded on two runs cannot be mistaken for one another."""
    return re.sub(r"[^A-Za-z0-9]+", "_", f"{bu} {run} {label}").strip("_") + ".xlsx"


def _detail_view(
    bu: str,
    scope: str,
    expanded_by_bu: dict[tuple[str, str], pd.DataFrame],
    auto_by_bu: dict[tuple[str, str], pd.DataFrame],
    run: str = RUN_BIG,
) -> None:
    # Both frames come straight from the cached `_backlog_data()` payload — no
    # recomputation on widget interactions.
    expanded = expanded_by_bu.get((bu, scope))
    if expanded is None or expanded.empty:
        st.info(
            "No big_regr cases found for this BU. "
            "Check that cases have the 'big_regr_desktop' / 'big_regr_mobile' "
            "label — new labels appear at the next reading (↻ beside the date of the data)."
        )
        return
    auto = auto_by_bu.get((bu, scope))
    if auto is None:
        auto = pd.DataFrame(columns=_AUTO_SLIM_COLS)

    s = _stats(expanded, auto)

    # ── Row 1: Total · Automated · Backlog · In progress · Partially · To update · N/A
    # Each tile is its own container so the download button can be stretched
    # over it (see `.st-key-tile_` in styles.py): clicking the number gives you
    # the rows behind it, with no second control on screen.
    # No help text: the label and the number say it, and an ⓘ on every tile was
    # six tooltips nobody opened.  What the categories mean lives in "How
    # numbers are calculated", once, where it can be read in context.
    tiles = [
        ("total", "Total", s["total"], s["u_total"], ""),
        ("automated", "Automated", s["automated"], s["u_auto"], ""),
        ("backlog", "Backlog", s["backlog"], s["u_back"],
         _backlog_badge_html(s["backlog"], s["total"])),
        ("in_progress", "In Progress", s["in_progress"], s["u_ip"], ""),
        ("partially_automated", "Partially Automated",
         s["partially_automated"], s["u_part"], ""),
        ("to_be_updated", "To be Updated", s["to_be_updated"], s["u_tbu"], ""),
        ("not_applicable", "Not Applicable", s["not_applicable"], s["u_na"], ""),
        ("unknown", "Unknown", s["unknown"], s["u_unk"], ""),
    ]
    # In Progress and Unknown are tiles only where there is something in them — as
    # in the table, where they appear only when they occur.  A row of tiles that
    # always carried a zero would be noise for every BU without one; leaving
    # Unknown out where it is NOT zero, as this row did until 2026-12-21, made the
    # tiles of Watsons Turkey add up to four less than their own Total.
    # The plan of Next Gen knows neither Partially nor To be Updated.
    only_if_any = {"in_progress", "unknown"} | (
        {"partially_automated", "to_be_updated"} if scope == "next_gen" else set())
    tiles = [t for t in tiles if t[0] not in only_if_any or t[2]]
    key_base = re.sub(r"[^A-Za-z0-9]+", "_",
                      f"{scope}_{bu}_{RUNS.index(run) if run in RUNS else 0}")
    evidence = _tile_evidence(bu, scope, run)     # cached: one build per run and refresh
    for col, (cat, label, n, u, badge) in zip(st.columns(len(tiles)), tiles):
        with col.container(key=f"tile_{key_base}_{cat}"):
            # "Partially" on the card, as in the table: the full name is wider than
            # one of eight cards.  The file it downloads keeps it.
            stat_card(st, "Partially" if cat == "partially_automated" else label,
                      n, u, badge_html=badge)
            # The row count comes from the tile's own number instead of being
            # counted back out of the CSV — the file no longer exists at render
            # time, and the two were always the same figure anyway.
            if evidence.empty or not n:
                continue
            st.download_button(
                f"Download the {n:,} rows behind {label}",
                _csv_writer(evidence, cat, bu, scope, run=run),
                file_name=_tile_file_name(bu, run, label),
                mime="application/vnd.openxmlformats-officedocument."
                     "spreadsheetml.sheet",
                # No `help`: the button is stretched invisibly over the whole
                # tile, so its tooltip followed the cursor across the card.
                key=f"dl_{key_base}_{cat}",
            )

    # ── Coverage, and what it saves ───────────────────────────────────────────
    # The time save is measured on the regression the BU runs, so it is shown
    # against that baseline only — never beside Small NR or Production Sanity,
    # where its coefficient would be divided by the wrong count.  Nor on a scope
    # where no BU has a coefficient, as the table does with its column.
    panels = _coverage_panel_html(s)
    if run == RUN_BIG and any(automation_save.config_for(b, scope).coefficient
                              for b in global_filter.bus_for_scope(scope)):
        panels += _automation_save_html(bu, scope, s, expanded)
    st.markdown(f"<div class='panels'>{panels}</div>", unsafe_allow_html=True)

    # ── Row 2: Framework breakdown ────────────────────────────────────────────
    frameworks = _framework_cards(s)
    if frameworks:
        section_title("Automated by Framework")
        # Each card carries its share of the Automated rows.  With a single
        # framework it would read "100%", which the card already says.  At least
        # three columns, so the cards keep the same width from one BU to the next.
        cols = st.columns(max(3, len(frameworks)))
        for col, (name, n, u) in zip(cols, frameworks):
            share = (f"<span class='pill pill-quiet'>{n / s['automated'] * 100:.1f}%</span>"
                     if len(frameworks) > 1 and s["automated"] else "")
            # Clickable like the tiles above: the file holds this framework's
            # rows, filtered by the same function that counted them.
            with col.container(key=f"tile_{key_base}_fw_{name.lower()}"):
                _stat_card(st, name, n, u, badge_html=share)
                if evidence.empty:
                    continue
                st.download_button(
                    f"Download the {n:,} rows behind {name}",
                    _csv_writer(evidence, "automated", bu, scope, run=run,
                                framework=name),
                    file_name=_tile_file_name(bu, run, name),
                    mime="application/vnd.openxmlformats-officedocument."
                         "spreadsheetml.sheet",
                    key=f"dl_{key_base}_fw_{name.lower()}",
                )

    # ── Pivot ─────────────────────────────────────────────────────────────────
    bu_key  = bu.lower().replace(" ", "_")
    run_key = RUNS.index(run) if run in RUNS else 0
    # The pivot key carries the run: without it the three would share one
    # widget state and a Country/Device choice made on one would silently
    # reappear on another, over different rows.
    _baseline_pivot(expanded, key_prefix=f"bl_{bu_key}_{scope}_{run_key}")


# ── render ────────────────────────────────────────────────────────────────────
def _backlog_pct_html(backlog: int, total: int) -> str:
    """The same health verdict as the card's pill, quiet enough for a table row.

    The pill's tinted background repeated on eight rows would fight the coverage
    bars for attention, so here it is just the percentage in the verdict colour.
    """
    if not total:
        return ""
    pct, over = _backlog_health(backlog, total)
    color = health_ink(COLORS["danger"] if over else COLORS["success"])
    return (
        f"<span class='bl-pct' style='color:{color}' "
        f"title='Backlog is {pct:.1f}% of the baseline Total "
        f"(healthy \u2264 {BACKLOG_OK_PCT:.0f}%).'>{pct:.1f}%</span>"
    )


def _legend_html(backlog: bool) -> str:
    """What the colours of the table mean, both of them: the coverage bands were
    spelled out while the green and red percentage in Outstanding was left to be
    guessed.  *backlog* only where the table draws that figure."""
    def dot(color: str, text: str) -> str:
        return f"<i style='background:{COLORS[color]}'></i>{text}"

    parts = ["<b>Coverage</b>" + dot("success", f"≥ {COVERAGE_TARGET:.0f}%")
             + dot("warning", f"≥ {COVERAGE_WARN:.0f}%") + dot("danger", "below")]
    if backlog:
        parts.append("<b>Backlog</b>" + dot("success", f"≤ {BACKLOG_OK_PCT:.0f}% of total")
                     + dot("danger", "above"))
    return "".join(f"<span class='rag'>{p}</span>" for p in parts)


def _save_figures(sv: automation_save.Saving) -> str:
    """The saved effort, one line per device (Desktop, Mobile), or the whole
    figure when the split is not known."""
    if not sv.by_device:
        return f'<span class="strong">{automation_save.fmt(sv.saved)}</span>'
    return ('<span class="save-split">'
            + "".join(f"<i>{d}</i><b>{automation_save.fmt(v)}</b>" for d, v in sv.by_device)
            + "</span>")


def _summary_table_html(df: pd.DataFrame, num_cols: list[str],
                        selected_bu: str = "",
                        backlog_health: bool = True,
                        saves: dict[str, automation_save.Saving | None] | None = None,
                        save_unit: str = "",
                        clickable: bool = False,
                        total: dict | None = None,
                        by: str = "Business Unit") -> str:
    """Presentation-grade HTML for the All-BU summary — same data as the native
    dataframe, with an RAG coverage bar and tidy typography.  Styling lives in
    the `.bl-summary` CSS block in styles.py.

    *selected_bu* marks the row the reader last opened, so they can find "their"
    BU in an eight-row table without counting down the rows.

    *clickable* turns each BU's name into a button and each row into a click
    target that opens the BU's window (`bu_popup`).  Off, the markup is exactly
    what it was before the window existed.

    *total* adds a last row over all the BUs (Next Gen: one project, whose coverage
    is quoted as one figure).  It opens nothing.

    *by* heads the first column: what a row is.

    *backlog_health* draws the health percentage under the Backlog number.  Off
    for Production Sanity: the 3% threshold was agreed for the regression
    baseline, and a verdict borrowed from another population is a verdict that
    has not been agreed at all.

    *saves* adds the Automation save column (Big No-Regression only, see
    `_summary_saves`): the effort saved per BU over the manual effort of all
    its tests, or "Not configured" where the BU has no coefficient — the same
    placeholder the detail view shows, so no row is silently blank.
    """
    strong_cols = {"Total", "Automated", "Backlog"}   # numbers a manager reads first
    # Three columns of outstanding work, stacked into one labelled cell.  They
    # answer the same question — what is not covered by a working script — and
    # three headers wide enough to hold "PARTIALLY AUTOMATED" cost more width
    # than the numbers inside them ever needed.
    stack_cols = [c for c in _STACK_COLS if c in num_cols]
    # The framework columns fold into the Automated cell; without an Automated
    # column to fold into they would have nowhere to go, so they stay as they were.
    fw_cols = ([c for c in _FRAMEWORK_ICONS if c in num_cols]
               if "Automated" in num_cols else [])
    # A framework no row uses is not a line to draw (and not a legend entry).
    fw_used = [c for c in fw_cols if int(df[c].sum())]
    items: list[tuple[str, object]] = []
    for c in num_cols:
        if c in fw_cols:
            continue
        if c == "Automated" and fw_cols:
            items.append(("auto", fw_used))
        elif c not in stack_cols or len(stack_cols) == 1:      # one figure is no stack
            items.append(("col", c))
        elif not any(k == "stack" for k, _ in items):
            items.append(("stack", stack_cols))
    # The scope radio above the tabs already filters the table to one scope, so
    # the column repeats the same pill on every row — a whole column of no
    # information, and the reason the table needed a horizontal scrollbar.  It
    # comes back if a view ever does mix scopes (the safety-net fallback).
    show_scope = df["Scope"].nunique() > 1 if "Scope" in df.columns else False
    # The column is named after the figure it actually leads with.  Where no row
    # has partial gaps — Production Sanity has no such category at all — the two
    # are the same number and the qualifier would describe a distinction that is
    # not on screen.
    leads_ex = (
        "Coverage excl. Partially %" in df.columns
        and bool((df["Coverage excl. Partially %"].round(1)
                  != df["Coverage %"].round(1)).any())
    )
    cov_head = "Coverage excl. Partially" if leads_ex else "Coverage"
    def _head_cell(kind: str, value: object) -> str:
        if kind == "col":
            return f'<th>{value}</th>'
        if kind == "auto":
            # A non-breaking space: the legend wraps between entries, never between
            # an icon and its name.
            legend = " · ".join(f"{_FRAMEWORK_ICONS[c]} {c}" for c in value)  # type: ignore[attr-defined]
            return ('<th>Automated'
                    + (f'<span class="th-sub fw-legend">{legend}</span>' if legend else '')
                    + '</th>')
        return '<th>Outstanding</th>'

    head = (
        '<thead><tr>'
        f'<th class="l">{html.escape(by)}</th>'
        + ('<th class="l">Scope</th>' if show_scope else '')
        + "".join(_head_cell(k, v) for k, v in items)
        + (f'<th>Automation save<span class="th-sub">'
           f'{html.escape(save_unit)}</span></th>' if saves is not None else '')
        + f'<th class="l">{cov_head}</th></tr></thead>'
    )
    body_rows = []
    every = [r for _, r in df.iterrows()] + ([pd.Series(total)] if total else [])
    for r in every:
        is_total = total is not None and r is every[-1]
        # The bar, the colour and the big figure are on coverage EXCLUDING the
        # partial gaps: the question this table is read for is "how are we doing
        # on the tests we have started".  The coverage over the whole baseline —
        # the figure the Business Unit's window opens on — stays underneath, so the
        # two can never be confused and the table still reconciles with the rest.
        real = float(r["Coverage %"])
        cov  = float(r.get("Coverage excl. Partially %", real) or real)
        _dot, color = coverage_health(cov)
        def _plain(col: str) -> str:
            return (f'<td class="{"strong" if col in strong_cols else "mut"}">'
                    f'{int(r[col]):,}'
                    + (_backlog_pct_html(int(r[col]), int(r["Total"]))
                       if col == "Backlog" and backlog_health else "")
                    + '</td>')

        def _stacked(cols: list[str]) -> str:
            # The health verdict rides with the LABEL, not after the figure: it
            # qualifies the backlog, and putting it right of the number pushed
            # the value column off the cell's right edge, so the figures no
            # longer sat under their own header.
            # Three fixed-width grid cells per line: health · label · figure.
            # Sharing a cell with the label let the health verdict widen that
            # column on the Backlog line only, and since the block is anchored
            # right, every row with a wider figure or a wider verdict shifted
            # sideways.  Fixed columns make the three lines — and all nine rows —
            # line up with each other.
            lines = ""
            for c in cols:
                health = (_backlog_pct_html(int(r[c]), int(r["Total"]))
                          if c == "Backlog" and backlog_health else "")
                lines += (f"<u>{health}</u>"
                          f"<i>{_STACK_LABELS.get(c, c)}</i>"
                          f"<b>{int(r[c]):,}</b>")
            # No "l" class: the cell keeps the table's right alignment, so the
            # figures line up under the header and with every other column.
            return f'<td><span class="stack">{lines}</span></td>'

        def _auto(cols: list[str], r: pd.Series = r) -> str:
            # The total as it always was, then one line per framework that has
            # rows: icon left, figure right, the same two-track grid idea as the
            # Outstanding block.  The icon says which framework in a word it
            # does not need; the header legend and the label say it for anyone
            # who has to ask.
            lines = "".join(
                f'<i role="img" aria-label="{c}" title="{c}">{_FRAMEWORK_ICONS[c]}</i>'
                f"<b>{int(r[c]):,}</b>"
                for c in cols if int(r[c]))
            return (f'<td class="strong"><span class="auto-total">{int(r["Automated"]):,}</span>'
                    + (f'<span class="fwstack">{lines}</span>' if lines else "")
                    + '</td>')

        nums = "".join(_plain(v) if k == "col" else _auto(v) if k == "auto" else _stacked(v)  # type: ignore[arg-type]
                       for k, v in items)
        # Only where the two differ: with no partial rows the second line would
        # repeat the first to the decimal, and a duplicated number reads as a
        # broken one.
        # The grey line says what it is: a bare second percentage under the
        # headline read as a typo, and a tooltip is not something a manager
        # hovers for.  The words mirror the header ("excl. Partially").
        ex_html = ""
        if abs(real - cov) >= 0.05:
            # In its own health colour: a BU can lead in green at 86.7% and be at
            # 67.2% over everything it has to cover, an amber figure that grey
            # small print let pass as a footnote to a green one.
            ink = health_ink(coverage_health(real)[1])
            ex_html = (
                f"<span class='cov-ex' title='Coverage over the WHOLE baseline, "
                f"partial gaps included — the figure the Business Unit&#39;s window "
                f"opens on.'>incl. Partially <b style='color:{ink}'>{real:.1f}%</b></span>"
            )
        elif abs(float(r.get("Coverage vs Automatable %", real)) - real) >= 0.05:
            doable = float(r["Coverage vs Automatable %"])
            ex_html = (f"<span class='cov-ex' title='Automated over what can be automated: "
                       f"the Not Applicable left out.'>vs Automatable "
                       f"<b style='color:{health_ink(coverage_health(doable)[1])}'>"
                       f"{doable:.1f}%</b></span>")
        cov_cell = (
            f'<td class="l"><div class="cov-wrap">'
            f'<div class="cov-track"><div class="cov-fill" '
            f'style="width:{min(cov, 100):.0f}%;background:{color}"></div></div>'
            f'<span class="cov-val" style="color:{health_ink(color)}">{cov:.1f}%</span>'
            f'</div>{ex_html}</td>'
        )
        if not int(r["Total"]):
            # A BU with no case in the run (Extended Production Sanity lists
            # every BU): no coverage to speak of, so no red 0.0% bar either.
            cov_cell = (f'<td class="l"><span class="cov-val" '
                        f'style="color:{COLORS["muted"]}">—</span></td>')
        elif int(r.get("Not Applicable", 0)) == int(r["Total"]):
            # Next Gen's Importer: nothing in it can be automated, so a red 0.0%
            # would report as missing what nobody can do.
            cov_cell = '<td class="l"><span class="sub">Nothing to automate</span></td>'
        save_td = ""
        if saves is not None:
            sv = saves.get(str(r["BU"]))
            save_td = (
                '<td class="mut"><span class="sub">Not configured</span></td>'
                if sv is None else
                f'<td>{_save_figures(sv)}'
                f'<span class="sub">of {automation_save.fmt(sv.effort)}</span></td>'
            )
        sel_cls  = " class='sel'" if selected_bu and str(r["BU"]) == selected_bu else ""
        scope_td = (f'<td class="l"><span class="scope-pill">'
                    f'{html.escape(str(r["Scope"]))}</span></td>') if show_scope else ''
        opens = clickable and not is_total
        if is_total:
            sel_cls = " class='total'"
        body_rows.append(
            f'<tr{sel_cls}{bu_popup.row_attr(str(r["BU"]), opens)}>'
            f'{bu_popup.name_cell(str(r["BU"]), opens)}'
            f'{scope_td}{nums}{save_td}{cov_cell}</tr>'
        )
    return (f'<div class="bl-summary{" bl-clickable" if clickable else ""}">'
            f'<table>{head}<tbody>{"".join(body_rows)}</tbody></table></div>')


def _total_row(expanded_by_bu: dict[tuple[str, str], pd.DataFrame], scope: str,
               label: str = "All Business Units") -> dict:
    """The scope as one: every row through the same `_stats`, never a sum of
    percentages."""
    frames = [e for (_bu, sc), e in expanded_by_bu.items() if sc == scope]
    return _summary_row(label, scope, _stats(
        pd.concat(frames, ignore_index=True), pd.DataFrame(columns=_AUTO_SLIM_COLS)))


def _run_picker(scope: str, popup: bool = False) -> str:
    """One run at a time.  Everything below it — table, tiles, coverage,
    frameworks, pivot — reports on the run picked here, so no two populations
    share a page.  Under the radios, one line says what the chosen run actually
    is — the same place Coverage describes its view.

    The BU window has a key of its own: it is drawn in the very run that opens
    it, beside the table's picker, and a widget key cannot be on screen twice.
    The window starts on the run the table is on (`_open_bu`) and then goes its
    own way."""
    key = f"bl_run_{scope}" + ("_bu" if popup else "")
    runs = runs_for(scope)
    # Seeded rather than given as `default`: the window's key is set before the
    # widget exists, and a widget with both is a warning on every run.  A run
    # this scope does not offer (left from before it was withdrawn) goes back
    # to the baseline instead of reaching the radio.
    if st.session_state.get(key) not in runs:
        st.session_state[key] = RUN_BIG
    with st.container(gap="xxsmall"):
        # One run is not a choice: its sentence says what the numbers are.
        run = runs[0] if len(runs) == 1 else choice.pick(
            "Run", runs, key=key, format_func=lambda r: f"{_RUN_ICONS[r]} {r}")
        st.caption(_run_meaning(run, scope))
    return run


BY_BU, BY_SERVICE = "Business Unit", "Service"


def _row_picker(scope: str) -> str:
    """What a row of the table is.  Next Gen is a set of services as much as a set of
    Business Units, and the plan is written by service: one table, cut either way."""
    if scope != "next_gen":
        return BY_BU
    key = "bl_rows_next_gen"
    if key not in st.session_state:          # a link to a service opens on the services
        st.session_state[key] = (BY_SERVICE if nextgen_bs.is_service(
            global_filter.opened(scope)) else BY_BU)
    return choice.pick("One row per", [BY_BU, BY_SERVICE], key=key,
                       format_func=lambda v: f"By {v}")


def _unconfirmed_note(name: str = "") -> str:
    """How many of the tests counted as automated are not automated on the case itself,
    in all of Next Gen or for one Business Unit or service; "" when none is.  The figure
    follows the plan, and whoever quotes it has to know how far the cases back it."""
    try:
        found = nextgen_bs.disagreements(name)
    except nextgen_bs.BrowserStackError as exc:
        logger.warning("Next Gen's cases could not be read: %s", exc)
        return "The cases could not be read, so the plan could not be checked against them."
    found = found[found["category"] == "automated"]
    if found.empty:
        return ""
    where = found["service"].value_counts()
    split = (" (" + ", ".join(f"{k} {int(v):,}" for k, v in where.items()) + ")"
             if len(where) > 1 else "")
    verb = "test counts" if len(found) == 1 else "tests count"
    return (f"{len(found):,} {verb} as automated because the plan says Passed, while the case's "
            f"own `{nextgen_bs.F_STATUS}` does not say Automated{split}.")


def _repeated_note(name: str = "") -> str:
    """The tests of the reference backlog that are counted in a service instead, for the
    readers who would miss them: of the whole table, of the reference, and of the runs
    not split by Business Unit, where it is."""
    if name not in ("", nextgen_bs.REFERENCE, nextgen_bs.NO_BU):
        return ""
    n = len(nextgen_bs.repeated())
    if not n:
        return ""
    them, are = ("test", "is") if n == 1 else ("tests", "are")
    return (f"{n:,} {them} of the {nextgen_bs.REFERENCE} {are} also in the run of a service: "
            f"counted once, there, with the service's result.")


def _nextgen_notes() -> list[str]:
    """What the reader of Next Gen's table has to know that no row of it says."""
    notes = [note] if (note := _unconfirmed_note()) else []
    if note := _repeated_note():
        notes.append(note)
    tests, runs = nextgen_bs.not_counted()
    if tests:
        notes.append(f"In {nextgen_bs.PLAN} but not counted here: {tests:,} tests in {runs:,} "
                     f"runs of no Business Unit on this dashboard.")
    if gone := nextgen_bs.without_tests():
        notes.append(f"No test in {nextgen_bs.PLAN} any more, so in no total: {', '.join(gone)}.")
    if new := nextgen_bs.new_results():
        notes.append(f"Counted as still to be automated, because nobody has said what they mean: "
                     f"tests with the result {', '.join(new)}.")
    return notes


def _load_run(run: str, scope: str, by: str = BY_BU):
    """(summary, expanded_by_bu, auto_by_bu) for the run, or None after saying
    why there is nothing to show."""
    spinner = ("📱 Computing Mobile App backlog — first load can take ~30-60s, "
               "then it's cached…" if scope == "mobile_app"
               else "Reading Next Gen from BrowserStack…" if scope == "next_gen"
               else f"Computing {run}…")
    try:
        with st.spinner(spinner):
            summary, expanded_by_bu, auto_by_bu = (
                _nextgen_data(by_service=True) if by == BY_SERVICE else _run_data(run, scope))
            if scope == "next_gen":
                freshness.note_read(scope, nextgen_bs.read_at())
    except nextgen_bs.BrowserStackError as exc:
        # Shown, never turned into zeros: a table of "0 automated" would be a figure.
        logger.warning("Next Gen could not be read from BrowserStack: %s", exc)
        freshness.note_read(scope, None)
        st.error(f"Next Gen could not be read from BrowserStack: {exc}")
        return None

    if summary is None or summary.empty:
        st.warning({
            RUN_SMALL: "No Small No-Regression rows yet — tick the `small_nr` "
                       "checkbox in TestRail.",
            RUN_SMOKE: "No Smoke rows yet — no Big No-Regression case has "
                       "priority Highest in TestRail.",
            RUN_PS:    "No Production Sanity rows yet — add the `prod_sanity` "
                       "label in TestRail.",
        }.get(run, "No baseline data found. Ensure cases have the "
                   "big_regr_desktop / big_regr_mobile labels in TestRail.")
             + "  New values appear at the next reading (↻ beside the date of the data).")
        return None
    return summary, expanded_by_bu, auto_by_bu


def _table_file_name(scope: str, run: str, by: str = BY_BU) -> str:
    """"automation_baseline_website_smoke_2026-12-21.csv": the run and the day of
    the data.  Every run used to download under one name, so a Production Sanity
    table and the regression's were told apart only by opening them."""
    name = nextgen_bs.PLAN if scope == "next_gen" else run
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    slug += "_by_service" if by == BY_SERVICE else ""
    return (f"automation_baseline_{scope}_{slug}_"
            f"{freshness.business_day(freshness.read_at(scope) or freshness.stamp()):%Y-%m-%d}.csv")


def _open_bu(scope: str, bu: str, run: str) -> None:
    """Open the window of the BU whose row was clicked, on the run the table is
    showing — in its Detail and, where Coverage has that run too, in Coverage."""
    from . import coverage_tab  # it imports this module as well
    st.session_state[f"bl_run_{scope}_bu"] = run
    coverage_tab.start_on(scope, bu, run)
    bu_popup.open_for(scope, bu)


def render_page() -> None:
    """The Backlog tab as the page draws it: the click listener, then the table.

    The listener is HERE, at page level, and not inside `render`'s fragment (see
    `bu_popup.clicked`).  The BU clicked is recorded before the table is drawn —
    it shows the BU just opened, not the one before it — and handed to the
    fragment through `bu_popup.hand_over`, which opens the window after the table."""
    scope, _bu = global_filter.current()
    picked = bu_popup.clicked()
    if picked:
        global_filter.select_bu(scope, picked)
        bu_popup.hand_over(picked)
    render()


@st.fragment
def render() -> None:
    """The Backlog tab: every Business Unit side by side.  A click on a BU opens
    its window (`bu_popup`).  Drawn by `render_page`, which owns the click."""
    # Taken first, whatever happens below: a BU handed over and not opened (an
    # error before the table) must not open a window on some later run.
    picked = bu_popup.take_handed_over()
    # Scope drives which baseline we show: Mobile App uses a priority-based
    # baseline (separate pipeline), everything else the big_regr label baseline.
    scope, _bu = global_filter.current()
    if scope == "martech":
        martech_tab.render(picked=picked)
        return
    run = _run_picker(scope)
    by = _row_picker(scope)
    loaded = _load_run(run, scope, by)
    if loaded is None:
        return
    summary, expanded_by_bu, _auto = loaded

    # ── Summary table ─────────────────────────────────────────────────────────
    scope_display = _SCOPE_DISPLAY.get(scope, "Website")
    display = summary[summary["Scope"] == scope_display].copy()
    if display.empty:
        # Never another scope's rows.  This used to fall back to the whole
        # summary "so the table is never blank": a scope with no Production
        # Sanity then listed the Website BUs, under its own heading
        # (seen live, 2026-11-10).  An empty table is honest; a full wrong one
        # is a number that gets forwarded.
        st.info(f"No {run} rows for {global_filter.scope_label(scope)} yet.")
        return
    # "Unknown" (the case is automated nowhere and no status explains the row)
    # is shown only when it occurs, so Total always equals the sum of the
    # columns.
    for empty_col in ("Unknown", "Playwright", "In Progress", *(
            ("Partially Automated", "To be Updated") if scope == "next_gen" else ())):
        if empty_col in display.columns and int(display[empty_col].sum()) == 0:
            display = display.drop(columns=[empty_col])
    # Column order is scope-aware: Java/TestIM for the Website, iOS/Android for
    # Mobile App (see `_summary_row`).
    num_cols = [col for col in ["Total", "Automated", "Java", "TestIM",
                                "Playwright", "iOS", "Android", "Backlog",
                                "In Progress", "Partially Automated", "To be Updated",
                                "Not Applicable", "Unknown"]
                if col in display.columns]

    # Automation save rides on the regression it was measured on — never beside
    # Small NR or Production Sanity (same rule as the panel in the window).  Where
    # NO BU of the scope has a coefficient there is no column either: the Mobile App
    # showed "Not configured" on every row.
    saves, save_unit = (_summary_saves(display, scope, expanded_by_bu) if run == RUN_BIG
                        else (None, ""))
    if saves is not None and not any(saves.values()):
        saves, save_unit = None, ""
    everything = "All Services" if by == BY_SERVICE else "All Business Units"
    total = _total_row(expanded_by_bu, scope, everything) if scope == "next_gen" else None
    export = pd.concat([display, pd.DataFrame([total])[display.columns]]) if total else display
    if by == BY_SERVICE:
        export = export.rename(columns={"BU": by})
    if saves is not None:
        suffix = f" ({save_unit})" if save_unit else ""
        per_row = [saves.get(str(b)) for b in display["BU"]]
        export = display.assign(**{
            f"Automation save{suffix}": [round(sv.saved, 2) if sv else None
                                         for sv in per_row],
            **{f"Automation save, {d.lower()}{suffix}": [
                round(dict(sv.by_device).get(d, 0.0), 2) if sv else None for sv in per_row]
               for d in ("Desktop", "Mobile")},
            f"Manual effort, all tests{suffix}": [round(sv.effort, 2) if sv else None
                                                  for sv in per_row],
        })

    # Header + RAG legend + export on ONE row.  The CSV is a text-sized label
    # next to the legend, not a button: managers forward these numbers into decks
    # and mails, so the export must exist — but it is a secondary action and a
    # full-width button dominated the row.  (The presentation table is custom
    # HTML, which has no built-in download, hence the explicit control.)
    c_title, c_meta = st.columns([3, 4], vertical_alignment="center")
    # The hint is the title's second line, not a block of its own: a small gap.
    with c_title, st.container(gap="xxsmall"):
        # inline-block <span>, not a block <div> — same reason as the legend
        # below: a block element collapses against Streamlit's -1rem markdown
        # margin and lands 8px below the legend it should be level with.
        section_title(everything, top=0)
        st.caption(f"Click a {by} to open its detail and coverage by area.")
    # Native horizontal flex row: legend and CSV share one optically centred
    # line, right-aligned against the table's right edge.
    with c_meta, st.container(
        key="summary_export", horizontal=True, vertical_alignment="center",
        horizontal_alignment="right", gap="small",
    ):
        # <span> (inline) rather than <div>: see the note in app.py's utility
        # bar — a block element collapses against Streamlit's -1rem markdown
        # margin and sits 8px below the row's centre.
        st.markdown(_legend_html(backlog="Backlog" in num_cols), unsafe_allow_html=True)
        st.download_button(
            "⬇ CSV",
            export.to_csv(index=False).encode("utf-8"),
            file_name=_table_file_name(scope, run, by),
            mime="text/csv",
            help="Download the table above as a CSV.",
        )
    st.markdown(_summary_table_html(
        display, num_cols,
        selected_bu=global_filter.opened(scope),
        saves=saves, save_unit=save_unit, clickable=True, total=total, by=by),
        unsafe_allow_html=True)
    if scope == "next_gen" and (notes := _nextgen_notes()):
        st.caption("  \n".join(notes))
    if picked:
        _open_bu(scope, picked, run)
    if run == RUN_EXT:
        _ext_case_list(display)


# ── Extended Production Sanity: its cases, and the Jira bugs they answer ─────
_CATEGORY_LABEL = {
    "automated": "Automated", "backlog": "Backlog", "to_be_updated": "To be updated",
    "in_progress": "In progress",
    "partially_automated": "Partially automated", "not_applicable": "Not applicable",
    "unknown": "Unknown",
}
_SCOPE_KEY = {v: k for k, v in _SCOPE_DISPLAY.items()} | {"Website": "website"}


def _case_automation(categories: list[str]) -> str:
    """One case over its configurations, in the dashboard's own categories:
    "Automated", or "Automated on 2 of 4" when its configurations differ."""
    if len(set(categories)) == 1:
        return _CATEGORY_LABEL.get(categories[0], categories[0])
    return f"Automated on {categories.count('automated')} of {len(categories)}"


@computed_cache(show_spinner=False)
def _ext_cases() -> dict[tuple[str, str], list[dict]]:
    """{(bu, scope): [case]} for the Extended Production Sanity run: id,
    title, TestRail link, automation and the Jira keys its refs cite — all
    from data already downloaded."""
    _summary, expanded_by_bu, _auto = _ext_prod_sanity_data()
    meta = {}
    for scope in {sc for _bu, sc in expanded_by_bu}:
        raw, _a, _r = _load_scope(scope)
        meta[scope] = (raw.drop_duplicates("case_id")
                       .assign(case_id=lambda d: d["case_id"].astype(int))
                       .set_index("case_id")[["title", "url", "refs"]])
    out: dict[tuple[str, str], list[dict]] = {}
    for (bu, scope), exp in expanded_by_bu.items():
        cases = []
        for cid, cats in exp.groupby(exp["case_id"].astype(int))["category"]:
            info = meta[scope].loc[cid] if cid in meta[scope].index else None
            cases.append({
                "case_id": int(cid),
                "title": str(info["title"] or "") if info is not None else "",
                "url": str(info["url"] or "") if info is not None else "",
                "automation": _case_automation(cats.tolist()),
                "refs": jira_client.extract_issue_keys(
                    str(info["refs"] or "") if info is not None else ""),
            })
        out[(bu, scope)] = cases
    return out


@st.cache_data(ttl=DAY_TTL, show_spinner=False)
def _jira_issues(keys: tuple[str, ...]) -> dict[str, dict]:
    """{key: {"summary", "status"}} for the keys Jira resolves, in ONE JQL
    search (read-only).  Jira rejects the whole query when one key does not
    exist, so a rejected batch is split in two until the bad key is alone —
    one wrong reference never hides the others.  Unreachable Jira raises,
    so the failure is not cached for the day."""
    if not keys or not jira_client.available():
        return {}
    try:
        found = jira_client.search_all(
            "key in ({})".format(", ".join(f'"{k}"' for k in keys)), ("summary", "status"))
    except jira_client.QueryRejected:
        if len(keys) == 1:
            return {}
        mid = len(keys) // 2
        return {**_jira_issues(keys[:mid]), **_jira_issues(keys[mid:])}
    return {i["key"]: {"summary": (i.get("fields") or {}).get("summary") or "",
                       "status": ((i.get("fields") or {}).get("status") or {}).get("name", "")}
            for i in found if i.get("key")}


def _ext_case_list(display: pd.DataFrame) -> None:
    """Below the Extended Production Sanity table: every BU as a dropdown with
    its cases, and, for each case whose refs cite Jira bugs, a dropdown with
    them.  (Streamlit 1.59 nests expanders.)"""
    cases = _ext_cases()
    keys = tuple(sorted({k for rows in cases.values() for c in rows for k in c["refs"]}))
    try:
        issues = _jira_issues(keys)
    except Exception:
        logger.exception("Jira unavailable for the Extended Production Sanity refs")
        issues = {}
    conf = jira_client._conf()
    browse = f"{conf[0]}/browse/" if conf else ""
    section_title("Cases by Business Unit", top=14)
    for _, r in display.iterrows():
        bu, scope = str(r["BU"]), _SCOPE_KEY.get(str(r["Scope"]), "website")
        rows = cases.get((bu, scope), [])
        with st.expander(f"**{bu}** · {len(rows)} case{'s' if len(rows) != 1 else ''}"):
            if not rows:
                st.caption("No case carries the `ext_prod_sanity` label yet.")
                continue
            st.dataframe(pd.DataFrame([{
                "Case": c["url"] or None, "Title": c["title"],
                "Automation": c["automation"], "Jira bugs": len(c["refs"]),
            } for c in rows]), hide_index=True, width="stretch", column_config={
                "Case": st.column_config.LinkColumn("Case", display_text=r".*/view/(\d+)"),
                "Title": st.column_config.TextColumn("Title", width="large")})
            for c in (c for c in rows if c["refs"]):
                n = len(c["refs"])
                with st.expander(f"🐞 C{c['case_id']} · {c['title'][:90]} · "
                                 f"{n} Jira bug{'s' if n != 1 else ''}"):
                    st.dataframe(pd.DataFrame([{
                        "Bug": browse + k,
                        "Title": issues.get(k, {}).get("summary") or "title not available",
                        "Status": issues.get(k, {}).get("status", ""),
                    } for k in c["refs"]]), hide_index=True, width="stretch", column_config={
                        "Bug": (st.column_config.LinkColumn(
                            "Bug", display_text=r".*/browse/(.*)") if browse
                            else st.column_config.TextColumn("Bug")),
                        "Title": st.column_config.TextColumn("Title", width="large")})


@st.fragment
def render_detail(*, popup: bool = False) -> None:
    """The Detail view of the Business Unit last opened, on the run picked here —
    tiles with their rows, coverage, automation save, frameworks and the pivot.
    *popup* is the BU window's, which has a run picker of its own
    (`_run_picker`)."""
    scope, bu = global_filter.current()
    run = _run_picker(scope, popup=popup)
    loaded = _load_run(run, scope, BY_SERVICE if scope == "next_gen"
                       and nextgen_bs.is_service(bu) else BY_BU)
    if loaded is None:
        return
    _summary, expanded_by_bu, auto_by_bu = loaded
    exp = expanded_by_bu.get((bu, scope))
    if exp is None or exp.empty:
        st.info(f"No case of **{bu}** carries the `ext_prod_sanity` label yet."
                if run == RUN_EXT else f"No {run} rows for **{bu}** in this scope.")
        return
    _detail_view(bu, scope, expanded_by_bu, auto_by_bu, run=run)
    if scope == "next_gen" and (notes := [n for n in (_unconfirmed_note(bu),
                                                      _repeated_note(bu)) if n]):
        st.caption("  \n".join(notes))
