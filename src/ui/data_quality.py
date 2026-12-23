"""Data-quality panel — the TestRail hygiene checklist, computed from cached data.

Surfaces the anomaly classes that were only discoverable by manual digging, so
the team gets an actionable clean-up list and the dashboard's numbers keep
their credibility in front of management:

  1. **Baseline cases with no country token** — big_regr-labelled cases whose
     country field matches no BU on their suite (the C4414081 class):
     they are invisible in every BU's baseline.
  2. **Unknown baseline rows** — rows whose status says automated but that are
     not attributed to the BU's automated set (or carry no status at all).
  3. **Counted, from an area to be deleted** — regression cases in a section named
     like "to be deleted" / "[DELETE]" / "deprecated" that are still in the figures.
  4. **Cases not attributable to any BU** — same token problem on the whole
     (non-deprecated) universe of shared suites: counted by no one.
  5. **Suspicious areas still holding cases** — those same sections, in full.
  6. **Playwright migration to finish** — label and status fields that disagree.

The first three change a figure on the page, and they are what the number in the
utility bar counts; the rest is hygiene.  All six were added up until 2026-12-21,
when a copy of the whole Superdrug suite parked under "[to be deleted]" in the
Savers one took the total to 6,384 and buried the 26 cases worth opening.  For the
same reason checks 1 and 4 leave out what already sits in an area to be deleted.

Everything is derived from the frames the dashboard already caches — the scan
adds ZERO TestRail calls.  Rendered as an expander at the bottom of the Backlog
tab with a CSV download for the clean-up work.

Scope-aware: checks 1 & 2 need country tokens, so they only produce findings for
the Website; Mobile App (no country dimension) gets the others.  Next Gen has
checks of its own: its plan against its cases (`_scan_next_gen`).
"""
from __future__ import annotations

import logging
import re

import pandas as pd
import streamlit as st

from .. import nextgen_bs
from ..bu_rules import ALL_COUNTRY_TOKENS, ALL_RULES
from ..freshness import computed_cache
from .styles import section_title

logger = logging.getLogger(__name__)

# Section names that should not hold active cases.
_SUSPICIOUS_AREA_RE = re.compile(
    r"to be delete|to delete|\[delete\]|deprecated|do not use|obsolete|trash",
    re.IGNORECASE,
)


def _tokens(mc) -> set[str]:
    return set(mc) if isinstance(mc, list) else set()


def _in_regression(labels) -> bool:
    return isinstance(labels, list) and ("big_regr_desktop" in labels
                                         or "big_regr_mobile" in labels)


def _scan(scope: str = "website") -> dict[str, pd.DataFrame]:
    """All applicable checks for *scope*, from the numbers on the page."""
    return (_scan_next_gen(nextgen_bs.read_at()) if scope == "next_gen"
            else _scan_testrail(scope))


@computed_cache(show_spinner=False)
def _scan_testrail(scope: str) -> dict[str, pd.DataFrame]:
    """All applicable checks for *scope*.  Raises on failure so st.cache_data
    never caches an error (retried next rerun).

    The country-token checks (1 & 2) only make sense where cases carry country
    tokens — Mobile App has no country dimension, so for that scope only the
    suspicious-areas and unknown-rows checks run."""
    from .backlog_tab import COUNTRY_COL, _load_scope

    raw, _auto, rules = _load_scope(scope)   # raw is already non-deprecated
    out: dict[str, pd.DataFrame] = {}

    # Token universe per suite (union across every BU sharing it).
    suite_tokens: dict[int, set[str]] = {}
    suite_bus:    dict[int, set[str]] = {}
    for r in rules:
        suite_tokens.setdefault(r.suite_id, set()).update(r.countries_filter or [])
        suite_bus.setdefault(r.suite_id, set()).add(r.bu)

    has_cols = {"labels", COUNTRY_COL, "suite_id", "case_id"} <= set(raw.columns)
    in_dead_area = (raw["section_path"].fillna("").str.contains(_SUSPICIOUS_AREA_RE)
                    if "section_path" in raw.columns
                    else pd.Series(False, index=raw.index))
    no_token_rows, orphan_rows, elsewhere = [], [], 0
    if not raw.empty and has_cols:
        for sid, all_toks in suite_tokens.items():
            if not all_toks:
                continue                       # single-country suite: token-free by design
            sub = raw[(raw["suite_id"] == sid) & ~in_dead_area]
            if sub.empty:
                continue
            # `toks=all_toks` binds the loop variable at definition time.
            unmatched = sub[~sub[COUNTRY_COL].apply(
                lambda mc, toks=all_toks: bool(_tokens(mc) & toks))]
            # A case whose every country is of no BU of this dashboard is not one to
            # fix: it is counted for the panel, never listed as a mistake.
            away = unmatched[COUNTRY_COL].apply(
                lambda mc: bool(_tokens(mc)) and not _tokens(mc) & set(ALL_COUNTRY_TOKENS))
            elsewhere += int((away & unmatched["labels"].apply(_in_regression)).sum())
            unmatched = unmatched[~away]
            bus_lbl = " / ".join(sorted(suite_bus.get(sid, set())))
            # to_dict("records") instead of iterrows: shared suites can have
            # thousands of unmatched rows, and iterrows is ~100× slower.
            cols = [c for c in ("case_id", "title", COUNTRY_COL,
                                "labels", "url") if c in unmatched.columns]
            for row in unmatched[cols].to_dict("records"):
                labels = row.get("labels")
                rec = {
                    "case_id":         int(row["case_id"]),
                    "title":           str(row.get("title", ""))[:80],
                    "suite":           f"{sid} ({bus_lbl})",
                    "countries":       ", ".join(sorted(_tokens(row.get(COUNTRY_COL))))
                                       or "(empty)",
                    "url":             row.get("url", ""),
                }
                (no_token_rows if _in_regression(labels) else orphan_rows).append(rec)
    out["baseline_no_token"] = pd.DataFrame(no_token_rows)
    out["orphan_cases"]      = pd.DataFrame(orphan_rows)
    out["elsewhere"]         = pd.DataFrame([{"cases": elsewhere}] if elsewhere else [])

    # Suspicious areas still holding active cases.
    area_rows = []
    sus = raw[in_dead_area]
    if not sus.empty:
        grouped = (sus.groupby(["suite_id", "section_path"])["case_id"]
                   .nunique().reset_index(name="cases"))
        for _, row in grouped.iterrows():
            bus_lbl = " / ".join(sorted(suite_bus.get(int(row["suite_id"]), set())))
            area_rows.append({
                "suite":   f"{int(row['suite_id'])} ({bus_lbl})",
                "area":    str(row["section_path"]),
                "cases":   int(row["cases"]),
            })
    out["suspicious_areas"] = pd.DataFrame(area_rows)

    # Unknown rows in the regression baseline, and the cases it counts from an
    # area that is to be deleted.
    unknown_rows, dead_rows = [], []
    dead = (sus.drop_duplicates("case_id")
            .assign(case_id=lambda d: d["case_id"].astype(int)).set_index("case_id")
            if not sus.empty else pd.DataFrame())
    from . import backlog_tab as bl
    loader = bl._mapp_backlog_data if scope == "mobile_app" else bl._backlog_data
    _summary, expanded_by_bu, _auto_by_bu = loader()
    for (bu, bu_scope), exp in expanded_by_bu.items():   # bu_scope: don't shadow `scope`
        if bu_scope != scope:
            continue
        if not dead.empty:
            counted = exp[exp["case_id"].astype(int).isin(dead.index)]
            for cid, n in counted.groupby(counted["case_id"].astype(int)).size().items():
                case = dead.loc[cid]
                dead_rows.append({"bu": bu, "case_id": int(cid),
                                  "title": str(case.get("title", ""))[:80], "rows": int(n),
                                  "area": str(case["section_path"]),
                                  "url": case.get("url", "")})
        unk = exp[exp["category"] == "unknown"] if "category" in exp.columns else exp.iloc[0:0]
        if not unk.empty:
            ids = sorted(unk["case_id"].astype(int).unique())
            unknown_rows.append({
                "bu":       bu,
                "rows":     int(len(unk)),
                "cases":    ", ".join(f"C{i}" for i in ids[:15])
                            + (" …" if len(ids) > 15 else ""),
            })
    out["unknown_rows"] = pd.DataFrame(unknown_rows)
    out["counted_dead"] = pd.DataFrame(dead_rows)

    out["label_missing"] = _automated_without_the_label(raw, rules, {
        bu: exp for (bu, bu_scope), exp in expanded_by_bu.items() if bu_scope == scope})
    out["playwright_migration"] = _playwright_migration(raw)

    return out


def _automated_without_the_label(raw: pd.DataFrame, rules: list,
                                 expanded_by_bu: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Cases whose status field says automated and whose rows do not, because that field
    speaks only for the cases carrying a label (`playwright`) and theirs is missing.
    The Unknown ones are left out: they have a check of their own."""
    from . import backlog_tab as bl

    if raw.empty or "labels" not in raw.columns:
        return pd.DataFrame()
    cases = (raw.drop_duplicates("case_id").assign(case_id=lambda d: d["case_id"].astype(int))
             .set_index("case_id"))
    found = []
    for bu, exp in expanded_by_bu.items():
        if "category" not in exp.columns:
            continue
        rules_bu = [r for r in rules if r.bu == bu]
        shown = (exp.assign(case_id=exp["case_id"].astype(int))
                 .groupby("case_id")["category"].agg(lambda s: set(s)))
        for cid, cats in shown.items():
            if not cats <= {"backlog", "not_applicable"} or cid not in cases.index:
                continue
            case = cases.loc[cid]
            have = {str(x).strip().lower() for x in case["labels"]} \
                if isinstance(case["labels"], list) else set()
            for col in bl._read_status_cols(raw, rules_bu):
                missing = [g - have for g in bl._label_gates(rules_bu, col)]
                if case[col] in bl._STATUS_AUTO and all(missing):
                    found.append({
                        "bu": bu, "case_id": cid, "title": str(case.get("title", ""))[:80],
                        "field": col.removeprefix("status_"), "says": case[col],
                        "missing_label": ", ".join(sorted(missing[0])),
                        "counted_as": ", ".join(sorted(bl._CATEGORY_LABELS[c] for c in cats)),
                        "url": case.get("url", "")})
                    break
    return pd.DataFrame(found)


@computed_cache(show_spinner=False)
def _scan_next_gen(read_at: float) -> dict[str, pd.DataFrame]:
    """Where Next Gen's plan and its cases do not say the same.  Not the TestRail checks:
    the figures come from the plan, so what can be wrong with them is there.  *read_at*
    makes one entry per reading: this source is read again on its own (`forget`)."""
    return {"ng_disagree": nextgen_bs.disagreement_list(),
            "ng_outside": nextgen_bs.outside_the_plan()}


# The field a Playwright case is automated by: it has none of its own.
PLAYWRIGHT_FIELD = "status_Automation Status"


def _playwright_migration(raw: pd.DataFrame) -> pd.DataFrame:
    """Cases labelled `playwright` whose status fields do not agree with it.

    The label is what makes a case count as Playwright, but it is NOT what makes
    it count as automated — that still comes from a status field.  So a labelled
    case with no automated status silently sits in the Backlog, and one that
    still carries a Testim status is a half-finished migration.  Both are
    invisible in every other view, which is exactly why they belong here.

    Returns an empty frame until the migration actually starts, so the panel is
    unchanged for as long as no case carries the label.
    """
    # Both constants come from the modules that OWN them, so the check can never
    # drift from the engine it is checking.
    from ..rules_engine import _PLAYWRIGHT_LABEL
    from .backlog_tab import _STATUS_AUTO

    cols = {"labels", "case_id"}
    if raw.empty or not cols <= set(raw.columns):
        return pd.DataFrame()

    labelled = raw[raw["labels"].apply(
        lambda ls: isinstance(ls, list)
        and any(str(x).strip().lower() == _PLAYWRIGHT_LABEL for x in ls))]
    if labelled.empty:
        return pd.DataFrame()

    status_cols = [c for c in labelled.columns if c.startswith("status_")]
    testim_cols = [c for c in status_cols if "Testim" in c]

    def _filled(row, columns) -> list[str]:
        return [c for c in columns
                if pd.notna(row.get(c)) and str(row.get(c)).strip()]

    rows = []
    for row in labelled.to_dict("records"):
        automated = [c for c in _filled(row, status_cols)
                     if str(row[c]).strip() in _STATUS_AUTO]
        stale     = [c for c in _filled(row, testim_cols)]
        if automated and not stale:
            continue                                  # clean migration
        problem = ("labelled playwright but no automated status — counts as "
                   "Backlog, not as Playwright" if not automated
                   else "its Automation Status is not automated: another tool's field is, and "
                        "the label makes it count as Playwright"
                   if PLAYWRIGHT_FIELD in status_cols and PLAYWRIGHT_FIELD not in automated
                   else "still carries a Testim status — clean the old field")
        rows.append({
            "case_id": int(row["case_id"]),
            "title":   str(row.get("title", ""))[:80],
            "problem": problem,
            "fields":  ", ".join(c.removeprefix("status_")
                                 for c in (stale or _filled(row, status_cols)))
                       or "(none filled)",
            "url":     row.get("url", ""),
        })
    return pd.DataFrame(rows)



# ── why a baseline row is Unknown ────────────────────────────────────────────
# Stable strings: they are the grouping key of the summary sheet, and the whole
# point of that sheet is that one fix clears a whole batch.
_R_NO_STATUS   = "No automation status on the case"
_R_WRONG_FIELD = "Automated in a field this BU's rules do not read"
_R_COUNTRY_EMPTY = "Automated, but the country field the rule reads is empty"
_R_COUNTRY_OTHER = "Automated, but the country field lists no country of this BU"
_R_COUNTRY_MISS  = "Automated, but not for this row's country"
_R_MISSING_LABEL = "Automated, but the rule reading that field needs a label the case lacks"
_R_NOT_AUTO      = "No status field carries an automated value"

# rule.country_field_label → the raw_cases column holding it
_COUNTRY_COL = {
    "multi_countries":          "multi_countries",
    "Testim Country Coverage":  "testim_country_coverage",
}


def _tok_list(v) -> list[str]:
    return [str(t) for t in v] if isinstance(v, list) else []


def _unknown_detail(bu: str, scope: str) -> pd.DataFrame:
    """Every Unknown baseline row of *bu*, with the reason it is Unknown and the
    TestRail fields that reason was read from.

    Built on demand — nobody pays for it unless they click the download.
    """
    from . import backlog_tab as bl

    loader = bl._mapp_backlog_data if scope == "mobile_app" else bl._backlog_data
    try:
        _summary, expanded_by_bu, _auto = loader()
        raw, _a, rules = bl._load_scope(scope)
    except Exception:                                                   # noqa: BLE001
        logger.exception("Unknown-reason detail failed")
        return pd.DataFrame()

    exp = expanded_by_bu.get((bu, scope))
    if exp is None or exp.empty or "category" not in exp.columns:
        return pd.DataFrame()
    unk = exp[exp["category"] == "unknown"]
    if unk.empty or raw.empty:
        return pd.DataFrame()

    rules_bu = [r for r in rules if r.bu == bu]
    read_status = {r.status_field_label for r in rules_bu}
    bu_tokens   = {t for r in rules_bu for t in r.countries_filter}
    status_cols = [c for c in raw.columns if c.startswith("status_")]
    meta_df = raw.drop_duplicates("case_id").copy()
    meta_df["case_id"] = meta_df["case_id"].astype(int)
    meta = meta_df.set_index("case_id").to_dict("index")

    rows = []
    for cid, country, device in zip(unk["case_id"].astype(int),
                                    unk["country_label"], unk["device"]):
        case = meta.get(cid, {})
        filled = {c.removeprefix("status_"): str(case[c]).strip()
                  for c in status_cols
                  if case.get(c) is not None and str(case.get(c)).strip()}
        auto_filled = {k: v for k, v in filled.items() if v in bl._STATUS_AUTO}

        # Rules whose status field carries an automated value on this case, and
        # of those the ones whose label gate is satisfied.  Splitting the two
        # matters: the Playwright rules read the generic "Automation Status" but
        # only for cases carrying the `playwright` label, so a case can have the
        # field a rule reads and still be out of that rule's reach.
        case_labels = {t.strip().lower() for t in _tok_list(case.get("labels"))}
        cand = [r for r in rules_bu
                if filled.get(r.status_field_label, "") in bl._STATUS_AUTO]
        open_rules = [r for r in cand
                      if all(w.strip().lower() in case_labels
                             for w in getattr(r, "labels_filter", []))]

        rule   = open_rules[0] if open_rules else None
        cfield = rule.country_field_label if rule else ""
        ctoks  = _tok_list(case.get(_COUNTRY_COL.get(cfield, ""), []))
        read_auto = bool(open_rules)

        if not filled:
            reason, detail = _R_NO_STATUS, ""
        elif auto_filled and not cand:
            reason = _R_WRONG_FIELD
            detail = (f"{', '.join(f'{k} = {v}' for k, v in auto_filled.items())}"
                      f" · this BU is decided by: {', '.join(sorted(read_status))}")
        elif cand and not open_rules:
            reason = _R_MISSING_LABEL
            needed = sorted({w for r in cand for w in getattr(r, "labels_filter", [])})
            detail = (f"{cand[0].status_field_label} = "
                      f"{filled[cand[0].status_field_label]} · needs label(s): "
                      f"{', '.join(needed)}")
        elif read_auto and not ctoks:
            reason = _R_COUNTRY_EMPTY
            detail = f"{cfield} is empty"
        elif read_auto and not (set(ctoks) & bu_tokens):
            reason = _R_COUNTRY_OTHER
            detail = f"{cfield} = {', '.join(ctoks)} · {bu} uses {', '.join(sorted(bu_tokens))}"
        elif read_auto:
            reason = _R_COUNTRY_MISS
            detail = f"{cfield} = {', '.join(ctoks)} · this row is {country}"
        else:
            reason = _R_NOT_AUTO
            detail = ", ".join(f"{k} = {v}" for k, v in filled.items())

        rows.append({
            "Case ID": f"C{cid}",
            "Title":   str(case.get("title", ""))[:120],
            "Country": country, "Device": device,
            "Reason":  reason,
            "Evidence": detail,
            "Section": case.get("section_path", ""),
            "Priority": case.get("priority_label", ""),
            "Labels": ", ".join(_tok_list(case.get("labels"))),
            "multi_countries": ", ".join(_tok_list(case.get("multi_countries"))),
            "Testim Country Coverage": ", ".join(_tok_list(case.get("testim_country_coverage"))),
            **{k: v for k, v in filled.items()},
            "TestRail Link": case.get("url", ""),
        })
    return pd.DataFrame(rows)


def _unknown_reason_summary(detail: pd.DataFrame) -> pd.DataFrame:
    """Rows and cases per reason — the sheet a lead fixes a batch from."""
    if detail.empty:
        return pd.DataFrame()
    g = (detail.groupby("Reason")
         .agg(Rows=("Case ID", "size"), Cases=("Case ID", "nunique"))
         .reset_index().sort_values("Rows", ascending=False))
    g["Example cases"] = [
        ", ".join(sorted(detail.loc[detail["Reason"] == r, "Case ID"].unique())[:10])
        for r in g["Reason"]
    ]
    g["Share of rows"] = (g["Rows"] / len(detail) * 100).round(1).astype(str) + "%"
    return g[["Reason", "Rows", "Cases", "Share of rows", "Example cases"]]


def _unknown_workbook(bu: str, scope: str):
    """Deferred payload: a two-sheet workbook, summary first.

    Falls back to a single CSV if no Excel engine is installed on the host —
    the file is the point, the format is not worth an exception in front of a
    user who just clicked Download.
    """
    def _build() -> bytes:
        detail  = _unknown_detail(bu, scope)
        summary = _unknown_reason_summary(detail)
        if detail.empty:
            return b""
        try:
            import io
            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="openpyxl") as xl:
                summary.to_excel(xl, sheet_name="Reasons", index=False)
                detail.to_excel(xl, sheet_name="Rows", index=False)
            return buf.getvalue()
        except Exception:                                               # noqa: BLE001
            logger.exception("Excel export unavailable, falling back to CSV")
            return detail.to_csv(index=False).encode("utf-8")
    return _build


# (key, title, what it means).  First the ones that change a figure on the page.
_AFFECTS_FIGURES = [
    ("baseline_no_token", "Regression cases in no figure",
     "Labelled for the regression, but their country field (`multi_countries`) "
     "matches no BU of the suite, so they are counted nowhere. Fix the field in "
     "TestRail."),
    ("unknown_rows", "Unknown baseline rows",
     "The case is automated nowhere, yet no status explains it — an "
     "automated-looking value in a field this BU's rules do not read, "
     "a country field left empty, or no status at all.  (A case automated on "
     "some other country/device counts as Partially Automated, not here.)"),
    ("label_missing", "Automated in the field, not counted as such",
     "On this Business Unit the field counts only on a case with the label, and these do "
     "not have it. Either the label is missing or the field is out of date."),
    ("counted_dead", "Counted, from an area to be deleted",
     "Regression cases in a section named like 'to be deleted' or 'deprecated': "
     "they are in the figures until they are deleted or marked Deprecated."),
    ("ng_disagree", "The plan and the case disagree",
     f"The figures follow the result in {nextgen_bs.PLAN}; the case's own Automation Status "
     f"says otherwise. One of the two is out of date: if it is the plan, the figure is wrong."),
]
_HYGIENE = [
    ("ng_outside", "Regression cases outside the plan",
     f"Tagged for the regression and not marked Not applicable, but in no run of "
     f"{nextgen_bs.PLAN}. The plan decides what is counted, so they are in no figure."),
    ("playwright_migration", "Playwright migration to finish",
     "Cases labelled `playwright` whose status fields disagree with the label: "
     "no automated status (so they count as Backlog, not Playwright), or a "
     "Testim status left behind by the migration."),
    ("orphan_cases", "Cases not attributable to any BU",
     "Outside the regression, on shared suites, with no matching country — "
     "counted by no BU anywhere in the dashboard."),
    ("suspicious_areas", "Areas to be deleted that still hold cases",
     "Sections named like 'to be deleted' or 'deprecated' with active cases in them."),
]


def applies_to(scope: str) -> bool:
    """Whether *scope* has checks: the ones the TestRail rules cover, and Next Gen,
    with its own.  Martech has none: it reads one plan on another TestRail instance,
    with no case-level baseline to check."""
    return scope == "next_gen" or any(r.scope == scope for r in ALL_RULES)


def _affecting(data: dict[str, pd.DataFrame]) -> int:
    """The findings that change a figure.  Unknown rows are one line per BU in their
    frame, so they bring a count of their own."""
    return sum(int(df["rows"].sum()) if key == "unknown_rows" else len(df)
               for key, _title, _desc in _AFFECTS_FIGURES
               if (df := data.get(key)) is not None and not df.empty)


def finding_count(scope: str = "website") -> int | None:
    """How many findings touch a figure of this scope — None when it can't be
    computed (e.g. the data isn't warm yet).  The number beside "Data quality"."""
    if not applies_to(scope):
        return None
    try:
        return _affecting(_scan(scope))
    except Exception:                                                   # noqa: BLE001
        logger.exception("Data-quality count failed")
        return None


def _unknown_downloads(df: pd.DataFrame, scope: str) -> None:
    """One workbook per BU, built only when its button is clicked.

    Unknown rows are the hardest finding to act on: the table says how many
    there are, not why.  The workbook opens on the reason breakdown precisely
    because the reasons repeat — one wrong field on a suite explains dozens of
    rows, and a lead fixes those in a single pass rather than case by case.
    """
    st.caption("Per business unit — sheet 1 groups the reasons, sheet 2 lists "
               "every row with the TestRail fields behind it.")
    # A wrapping flex row, one button per table row and in the same order, so a
    # reader goes straight from the number to the file behind it.  No column
    # arithmetic: the row reflows on its own however many BUs are listed.
    with st.container(key=f"dq_unk_row_{scope}", horizontal=True,
                      vertical_alignment="center", gap="small"):
        for _, r in df.iterrows():
            bu = str(r["bu"])
            st.download_button(
                f"⬇ {bu} · {int(r['rows']):,}",
                _unknown_workbook(bu, scope),
                file_name=f"{bu.replace(' ', '_')}_unknown_rows.xlsx",
                mime="application/vnd.openxmlformats-officedocument."
                     "spreadsheetml.sheet",
                key=f"dq_unk_{scope}_{bu}",
                help=f"Every Unknown row of {bu}, each with the reason it could "
                     f"not be classified and the fields that reason was read "
                     f"from.",
            )


def render_body(scope: str = "website") -> None:
    """The panel contents WITHOUT a container, so the caller decides whether it
    lives in a popover (utility bar) or an expander."""
    if not applies_to(scope):
        st.caption("These checks read the TestRail baseline. Martech has none: its "
                   "backlog is one plan, shown as it stands in the Backlog tab.")
        return
    # Marker class — `[data-testid="stPopoverBody"]:has(.dq-panel)` in styles.py
    # widens the popover for this panel only (the chat popover keeps its own).
    st.markdown('<div class="dq-panel"></div>', unsafe_allow_html=True)
    try:
        data = _scan(scope)
    except Exception:                                                   # noqa: BLE001
        logger.exception("Data-quality scan failed")
        st.caption("Could not run the hygiene checks right now.")
        return

    if not any(len(df) for df in data.values()):
        st.success("Nothing to fix.")
        return

    frames_for_csv: list[pd.DataFrame] = []

    def show(checks: list[tuple[str, str, str]]) -> None:
        for key, title, desc in checks:
            df = data.get(key)
            if df is None or df.empty:
                continue
            n = int(df["rows"].sum()) if key == "unknown_rows" else len(df)
            st.markdown(f"**{title}** · {n:,}")
            st.caption(desc)
            cfg = {"url": st.column_config.LinkColumn("Open", display_text="↗", width="small"),
                   "case": st.column_config.TextColumn("Case"),
                   "case_id": st.column_config.NumberColumn("Case", format="%d"),
                   **{c: st.column_config.Column(c.replace("_", " ").capitalize())
                      for c in df.columns if c not in ("url", "case_id", "case", "bu")},
                   "bu": st.column_config.TextColumn("BU")}
            # The way into TestRail next to the case it opens: last, it was past the
            # panel's right edge.
            lead = [c for c in ("bu", "case_id", "case", "url") if c in df.columns]
            st.dataframe(df, width="stretch", hide_index=True,
                         column_order=lead + [c for c in df.columns if c not in lead],
                         column_config={k: v for k, v in cfg.items() if k in df.columns})
            if key == "unknown_rows":
                _unknown_downloads(df, scope)
            frames_for_csv.append(df.assign(check=key))

    n = _affecting(data)
    section_title(f"Changing a figure on this page · {n:,}" if n
                  else "Nothing changes a figure on this page", top=0)
    show(_AFFECTS_FIGURES)
    if not (away := data.get("elsewhere", pd.DataFrame())).empty:
        st.caption(f"{int(away['cases'].iloc[0]):,} more regression cases are "
                   f"only for countries of no Business Unit on this dashboard: not counted, "
                   f"and nothing to fix.")
    if any(not data.get(k, pd.DataFrame()).empty for k, _t, _d in _HYGIENE):
        section_title("Hygiene, with no effect on the figures", top=10)
        show(_HYGIENE)

    if not frames_for_csv:              # only cases of other Business Units: nothing to fix
        return
    combined = pd.concat(frames_for_csv, ignore_index=True)
    st.download_button(
        "⬇ Clean-up list (CSV)",
        combined.to_csv(index=False).encode("utf-8"),
        file_name=f"data_quality_{scope}.csv",
        mime="text/csv",
    )
