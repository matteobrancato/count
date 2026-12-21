"""The Next Gen (BrowserStack) section — beta, beside Microservices.

It draws the same project twice on purpose: once with the rule the Microservices
scope uses today, so the two sections can be put side by side, and once counting
every country a case applies to.  Which of the two becomes THE figure is not
decided, and the page says so before showing any number: this dashboard is read by
people who forward what they see.

The data and its rules are in `nextgen_bs`; this module only draws them.
"""
from __future__ import annotations

import html
import io
import logging

import pandas as pd
import streamlit as st

from .. import freshness
from .. import nextgen_bs as ng
from . import global_filter
from .styles import COLORS, section_title, stat_card

logger = logging.getLogger(__name__)

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_LINK = {"Case": st.column_config.LinkColumn("Case", display_text=r".*[?&]q=(.+)$"),
         "Title": st.column_config.TextColumn("Title", width="large")}


def _load():
    """(cases, read_at), or None after saying why there is nothing to show.  A
    failure is shown, never turned into zeros."""
    try:
        with st.spinner("Reading Next Gen from BrowserStack…"):
            loaded = ng.load()
    except ng.BrowserStackError as exc:
        freshness.note_read("next_gen_bs", None)
        logger.warning("Next Gen could not be read from BrowserStack: %s", exc)
        st.error(f"Next Gen could not be read from BrowserStack: {exc}")
        return None
    freshness.note_read("next_gen_bs", loaded[1])
    return loaded


def _xlsx(frame: pd.DataFrame, sheet: str):
    """A deferred payload for `st.download_button`: built only when clicked."""
    def _build() -> bytes:
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as xl:
            frame.to_excel(xl, sheet_name=sheet[:31], index=False)
        return buf.getvalue()
    return _build


def _cards(figures: dict[str, int | str]) -> None:
    for col, (name, value) in zip(st.columns(len(figures)), figures.items()):
        stat_card(col, name, value)


def _table_html(summary: pd.DataFrame) -> str:
    """The per-BU table.  A category nobody is in is not a column, so Total is
    always the sum of what is shown."""
    cats = [c for c in ng.CATEGORIES if int(summary[c].sum())]
    head = ("<thead><tr><th class='l'>Business Unit</th><th>Total</th>"
            + "".join(f"<th>{html.escape(c)}</th>" for c in cats)
            + "<th class='l'>Coverage</th></tr></thead>")
    total = {"BU": "All", "Total": int(summary["Total"].sum()),
             **{c: int(summary[c].sum()) for c in ng.CATEGORIES}}
    total["Coverage %"] = ng.coverage(total)
    body = []
    for row, strong in [(r, False) for r in summary.to_dict("records")] + [(total, True)]:
        pct = float(row["Coverage %"])
        name = html.escape(str(row["BU"]))
        # Brand blue, never the RAG colours: the 80% target belongs to the agreed
        # coverage, and no rule has been agreed here yet.
        body.append(
            f"<tr><td class='l'>{f'<b>{name}</b>' if strong else name}</td>"
            f"<td class='strong'>{int(row['Total']):,}</td>"
            + "".join(f"<td class='{'strong' if c == ng.AUTOMATED else 'mut'}'>"
                      f"{int(row[c]):,}</td>" for c in cats)
            + "<td class='l'><div class='cov-wrap'><div class='cov-track'>"
              f"<div class='cov-fill' style='width:{min(pct, 100):.0f}%;"
              f"background:{COLORS['brand']}'></div></div>"
              f"<span class='cov-val' style='color:{COLORS['ink']}'>{pct:.1f}%</span>"
              "</div></td></tr>")
    return (f"<div class='bl-summary'><table>{head}<tbody>{''.join(body)}</tbody>"
            "</table></div>")


def render() -> None:
    """The Backlog tab under the Next Gen (BrowserStack) scope."""
    section_title("Next Gen · BrowserStack (beta)", top=0)
    st.warning(
        "Test section: the counting rule is not agreed yet, so please do not quote these "
        "figures. **Microservices is unchanged** and still reads TestRail, which the Next "
        "Gen team no longer updates.", icon="🚧")
    loaded = _load()
    if loaded is None:
        return
    every, _read_at = loaded
    # Cases only for countries of no BU here: said once, below, and in no figure.
    cases = [c for c in every if not ng.elsewhere(c)]
    away = sum(1 for c in every if c.counted) - sum(1 for c in cases if c.counted)
    live = [c for c in cases if c.counted]
    st.caption(
        f"{len(every):,} cases in project {ng.PROJECT}, {len(live):,} of them live "
        f"regression cases"
        + (f" · {away:,} more are only for countries of no Business Unit on this dashboard, "
           f"and are not counted" if away else ""))

    # ── 1. like for like with the section next door ───────────────────────────
    same = ng.same_rule_rows(cases)
    f = ng.counts_of(same)
    section_title("Same rule as Microservices", top=14)
    _cards({"Total": len(same), "Automated": f[ng.AUTOMATED],
            "Partially Automated": f[ng.PARTIALLY],
            "Other": len(same) - f[ng.AUTOMATED] - f[ng.PARTIALLY],
            "Coverage": f"{ng.coverage(f):.1f}%"})
    st.caption(
        f"Only the cases with a Java Country Coverage are counted: "
        f"{same['Case'].nunique():,} of {len(live):,}. Automated cases that are not of type "
        f"API are Partially Automated.")

    # ── 2. every country a case applies to ────────────────────────────────────
    rows = ng.every_country_rows(cases)
    table = ng.summary(rows, order=global_filter.bus_for_scope("website"))
    section_title("Every country a case applies to", top=14)
    st.markdown(_table_html(table), unsafe_allow_html=True)
    st.caption(
        f"One row per case and country, for {rows['Case'].nunique():,} of {len(live):,} "
        "cases (the others have no country). Partially Automated = automated in another "
        "country only.")
    st.download_button("⬇ CSV", table.to_csv(index=False).encode("utf-8"),
                       file_name="nextgen_browserstack.csv", mime="text/csv", key="ng_bs_csv")

    # ── 3. what BrowserStack is missing ───────────────────────────────────────
    section_title("To complete in BrowserStack", top=14)
    gaps = {reason: found for reason, found in ng.to_complete(cases).items() if found}
    if not gaps:
        st.caption("Nothing is missing.")
    for i, (reason, found) in enumerate(gaps.items()):
        with st.expander(f"{reason} · {len(found):,}"):
            frame = ng.cases_frame(found)
            st.dataframe(frame, hide_index=True, width="stretch", column_config=_LINK)
            st.download_button(f"⬇ Excel · {len(found):,} cases", _xlsx(frame, "To complete"),
                               file_name=f"nextgen_to_complete_{i + 1}.xlsx", mime=_XLSX,
                               key=f"ng_bs_gap_{i}")
