from __future__ import annotations

import pandas as pd
import streamlit as st

from .. import metrics
from ..bu_rules import ALL_RULES, MAPP_MARKETS, MAPP_PLATFORMS
from ..rules_engine import evaluate_rules
from . import backlog_tab, global_filter
from .styles import COLORS


# --------------------------------------------------------------------- helpers
def _bu_country_map(scope: str) -> dict[str, list[str]]:
    """Return {bu: [country labels]} for rules matching a scope."""
    if scope == "mobile_app":
        # The app's markets, the same ones its baseline rows carry (`_mapp_rows`).
        return {bu: list(MAPP_MARKETS.get(bu, (bu,)))
                for bu in sorted({r.bu for r in ALL_RULES if r.scope == scope})}
    out: dict[str, set[str]] = {}
    for r in ALL_RULES:
        if r.scope != scope:
            continue
        out.setdefault(r.bu, set())
        if r.country_labels:
            out[r.bu].update(r.country_labels.values())
        elif r.implicit_country:
            out[r.bu].add(r.implicit_country)
        else:
            out[r.bu].add(r.bu)
    return {bu: sorted(cs) for bu, cs in sorted(out.items())}


def _bu_country_picker(tree: dict[str, list[str]], key_prefix: str) -> dict[str, list[str]]:
    """Render a nested checkbox tree. Returns {bu: [selected countries]}."""
    selected: dict[str, list[str]] = {}
    for bu, countries in tree.items():
        with st.container():
            c1, c2 = st.columns([0.5, 3])
            # Real label (collapsed visually) = accessible name for screen
            # readers, and no Streamlit empty-label warning.
            checked = c1.checkbox(bu, value=True, key=f"{key_prefix}_bu_{bu}",
                                  label_visibility="collapsed")
            c2.markdown(f"**{bu}**")
            if not checked:
                continue
            if len(countries) <= 1:
                selected[bu] = countries
                continue
            with st.expander(f"{len(countries)} countries", expanded=False):
                picks = []
                for ctry in countries:
                    if st.checkbox(ctry, value=True, key=f"{key_prefix}_{bu}_{ctry}"):
                        picks.append(ctry)
                selected[bu] = picks
    return selected


def _mapp_rows(automated: pd.DataFrame) -> pd.DataFrame:
    """The Mobile App's automated cases in its baseline's unit: one row per
    case × platform (iOS and Android) × market of the BU, as the Backlog and
    Coverage tabs count it (Matteo, 2026-10-06).  The rules engine emits one
    row per OS in the "MAPP Automation Operating System" field, with the BU as
    the only country — a field only two BUs fill."""
    if automated.empty:
        return automated
    cases = (automated.drop_duplicates(subset=["bu", "case_id"])
             .drop(columns=["country_label", "device"]))
    grid = pd.DataFrame([(bu, m, p) for bu in cases["bu"].unique()
                         for m in MAPP_MARKETS.get(bu, (bu,)) for p in MAPP_PLATFORMS],
                        columns=["bu", "country_label", "device"])
    return cases.merge(grid, on="bu").reset_index(drop=True)


def _sanity_rows(scope: str) -> pd.DataFrame:
    """The automated rows of the Production Sanity RUN, the ones the Backlog table
    counts.  This card used to read the `prod_sanity` label off every automated row,
    Testim's included, long after it was agreed that a sanity baseline counts Testim
    on Watsons Turkey only (2026-10-20): Drogas had 282 here and 230 there, on the
    same day and under the same name."""
    columns = ["bu", "case_id", "country_label", "device"]
    _summary, expanded_by_bu, _auto = backlog_tab._run_data(backlog_tab.RUN_PS, scope)
    rows = [exp[exp["category"] == "automated"].assign(bu=bu)[columns]
            for (bu, sc), exp in expanded_by_bu.items() if sc == scope]
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=columns)


def _apply_selection(df: pd.DataFrame, selection: dict[str, list[str]]) -> pd.DataFrame:
    if df.empty or not selection:
        return df.iloc[0:0]
    masks = []
    for bu, countries in selection.items():
        if not countries:
            continue
        masks.append((df["bu"] == bu) & (df["country_label"].isin(countries)))
    if not masks:
        return df.iloc[0:0]
    combined = masks[0]
    for m in masks[1:]:
        combined = combined | m
    return df[combined]


# Raw frame columns → the words used everywhere else on the dashboard.
_BREAKDOWN_LABELS = {
    "bu":            "Business Unit",
    "country_label": "Country",
    "device":        "Device",
    "count":         "Automated Rows",
}


def _breakdown_table(subset: pd.DataFrame, keys: list[str]) -> None:
    """One breakdown table with human column names.

    `metrics.breakdown_by` returns the raw frame columns (`bu`, `count`), which
    read as database internals next to cards that say "Automated Cases".
    """
    df = metrics.breakdown_by(subset, keys)
    st.dataframe(
        df.rename(columns=_BREAKDOWN_LABELS), width="stretch", hide_index=True,
        column_config={
            "Automated Rows": st.column_config.NumberColumn(
                "Automated Rows", format="localized",
                help="Expanded rows: one per case × country × device."),
        },
    )


# --------------------------------------------------------------------- cards
# The two platforms a card splits its total into, per scope.
_PLATFORMS = {"mobile_app": (("🍎", "iOS"), ("🤖", "Android"))}
_BROWSER = (("🖥", "Desktop"), ("📱", "Mobile"))


def _metric_card(title: str, subset: pd.DataFrame, accent: str,
                 meaning: str = "", scope: str = "website") -> None:
    """One total with its breakdowns.  *meaning* is written on the card, not left to
    a tooltip: these are the figures most easily taken for the ones in the table."""
    tot = metrics.totals(subset)
    cases = int(subset["case_id"].nunique()) if not subset.empty else 0
    split = " &nbsp;·&nbsp; ".join(
        f'{icon} {name} <b style="color:{COLORS["text"]}">'
        f'{int((subset["device"] == name).sum()) if not subset.empty else 0:,}</b>'
        for icon, name in _PLATFORMS.get(scope, _BROWSER))
    st.markdown(
        f"""
        <div style="
            padding:18px 22px;border-radius:16px;
            background:linear-gradient(135deg,{accent}1f,{accent}08);
            border:1px solid {accent}3a;margin-bottom:8px;
            box-shadow:0 1px 3px rgba(15,23,42,0.05)">
            <div style="font-size:12.5px;color:{COLORS['muted']};text-transform:uppercase;
                        letter-spacing:0.07em;font-weight:700">{title}</div>
            <div style="font-size:36px;font-weight:800;color:{COLORS['ink']};margin-top:4px;
                        letter-spacing:-0.02em;line-height:1.05">
                {tot['total']:,}
                <span style="font-size:13px;font-weight:500;letter-spacing:0;
                             color:{COLORS['muted']}">rows · {cases:,} cases</span>
            </div>
            <div style="font-size:13px;color:{COLORS['muted']};margin-top:6px">
                {split}
            </div>
            <div style="font-size:12px;color:{COLORS['muted']};margin-top:8px;
                        min-height:36px;line-height:1.5">{meaning}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.expander("Breakdown", expanded=True):
        t1, t2, t3 = st.tabs(["By BU", "By Country", "By Device"])
        for tab, keys in ((t1, ["bu"]),
                          (t2, ["bu", "country_label"]),
                          (t3, ["bu", "country_label", "device"])):
            with tab:
                _breakdown_table(subset, keys)


# --------------------------------------------------------------------- render
def applies_to(scope: str) -> bool:
    """Whether the Overview has anything to count: it reads the TestRail rules, and
    Next Gen (BrowserStack) and Martech (one plan) have none."""
    return any(r.scope == scope for r in ALL_RULES)


def render() -> None:
    """The Overview window's body.  Not a fragment of its own: app.py calls it
    inside an st.dialog, which already reruns on its own, and the dialog body
    runs only while the window is open — so, unlike the tab it used to be, it
    costs nothing on every other click."""
    # Scope comes from the GLOBAL control bar, like every other section.
    scope, _bu = global_filter.current()
    scope_lbl  = global_filter.scope_label(scope)

    if scope == "martech":
        st.info("The Overview counts automated cases against the TestRail baseline. "
                "Martech has no baseline: its backlog is one plan, shown in the "
                "Backlog tab.")
        return
    rules = [r for r in ALL_RULES if r.scope == scope]
    if not rules:
        st.info(f"No rules defined for {scope_lbl}.")
        return
    with st.spinner("📱 Loading Mobile App data — first load can take ~30-60s, "
                    "then it's cached…" if scope == "mobile_app" else "Loading…"):
        result = evaluate_rules(tuple(r.name for r in rules))
    automated_all = result.automated
    if scope == "mobile_app":
        automated_all = _mapp_rows(automated_all)
    if automated_all.empty:
        st.info(f"No automated cases for {scope_lbl} yet.")
        return

    # The BU filter used to own a quarter of the page, to the LEFT of the
    # numbers — so the first thing an executive read was a column of
    # checkboxes.  It is now one quiet line above them, and the numbers get the
    # full width.  (The picker still runs every rerun inside the popover, so the
    # selection it returns is always current.)
    tree = _bu_country_map(scope)
    n_all = len(tree)
    # Key is per-scope so switching scope never carries a stale selection.
    n_on  = sum(1 for bu in tree
                if st.session_state.get(f"ov_{scope}_bu_{bu}", True))
    label = ("🔎 All Business Units" if n_on == n_all
             else f"🔎 {n_on} of {n_all} Business Units")
    with st.container(key="ov_filter", horizontal=True,
                      horizontal_alignment="right", gap="small"):
        with st.popover(label):
            selection = _bu_country_picker(tree, key_prefix=f"ov_{scope}")

    automated = _apply_selection(automated_all, selection)

    smoke  = metrics.select_smoke(automated)
    regr   = metrics.select_regression(automated)
    has_run = backlog_tab.RUN_PS in backlog_tab.runs_for(scope)
    sanity = (_apply_selection(_sanity_rows(scope), selection) if has_run
              else metrics.select_prod_sanity(automated))
    # A scope with no Production Sanity suite (the Mobile App) would show a
    # permanent "0" — read as "nothing covered" rather than "not a thing here".
    # The card stays wherever the suite exists, and anywhere a case carries the
    # label anyway, so a real number is never hidden.
    show_ps = has_run or not sanity.empty
    cols = st.columns(3 if show_ps else 2, gap="medium")
    c1, c2 = cols[0], cols[1]
    with c1:
        _metric_card(
            "Smoke Suite", smoke, COLORS["warning"],
            meaning="Every automated case with priority Highest, in the regression "
                    "or not.", scope=scope,
        )
    with c2:
        _metric_card(
            "All Automated", regr, COLORS["brand"],
            meaning="Every automated case, not only the regression the table "
                    "measures.", scope=scope,
        )
    if show_ps:
        with cols[2]:
            _metric_card("Production Sanity", sanity, COLORS["success"],
                         meaning=("The Automated of the Production Sanity run." if has_run
                                  else "Automated cases labelled prod_sanity."),
                         scope=scope)
