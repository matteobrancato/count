"""The Automated cell: its total, and one line per framework under it.

Java, TestIM and Playwright used to be three columns of their own.  They answer
one question — automated with what — and a reader had to add them up to see they
were the Automated figure; they now sit under it, as Outstanding stacks its
categories.  What can go wrong is quiet: lines that do not add up to the total, a
framework with no rows drawn as a 0, a legend naming a framework nothing uses, the
old columns still taking width, the export losing its columns.
"""
from __future__ import annotations

import re

import pandas as pd

from src.ui import backlog_tab as bl

ICON = bl._FRAMEWORK_ICONS
NUM = ["Total", "Automated", "Java", "TestIM", "Playwright", "Backlog"]


def _df(*rows):
    return pd.DataFrame([{"BU": bu, "Scope": "Website", "Total": 100, "Automated": java + tm + pw,
                          "Java": java, "TestIM": tm, "Playwright": pw, "Backlog": 5,
                          "Coverage %": 50.0, "Coverage excl. Partially %": 50.0}
                         for bu, java, tm, pw in rows])


def _auto_cells(out):
    """[(total, [(framework-icon, figure), ...])] for every body row."""
    cells = re.findall(r'<td class="strong"><span class="auto-total">([\d,]+)</span>'
                       r'(?:<span class="fwstack">(.*?)</span>)?</td>', out)
    return [(int(t.replace(",", "")),
             [(i, int(n.replace(",", ""))) for i, n in re.findall(r"<i [^>]*>(.*?)</i><b>([\d,]+)</b>", lines)])
            for t, lines in cells]


class TestTheStack:
    def test_the_lines_add_up_to_the_total_on_every_row(self):
        out = bl._summary_table_html(_df(("ICI", 110, 946, 3605), ("TPS", 14, 368, 3216)), NUM)
        cells = _auto_cells(out)
        assert [t for t, _ in cells] == [4661, 3598]
        assert all(sum(n for _, n in lines) == total for total, lines in cells)

    def test_the_order_is_java_then_testim_then_playwright(self):
        (_, lines), = _auto_cells(bl._summary_table_html(_df(("ICI", 1, 2, 3)), NUM))
        assert [i for i, _ in lines] == [ICON["Java"], ICON["TestIM"], ICON["Playwright"]]

    def test_a_framework_with_no_rows_is_not_drawn_as_a_zero(self):
        out = bl._summary_table_html(_df(("SV", 0, 306, 653), ("WUA", 0, 0, 36)), NUM)
        (_, sv), (_, wua) = _auto_cells(out)
        assert [i for i, _ in sv] == [ICON["TestIM"], ICON["Playwright"]]
        assert [i for i, _ in wua] == [ICON["Playwright"]]          # one framework: one line
        assert ">0</b>" not in out

    def test_no_automated_means_the_total_alone(self):
        (total, lines), = _auto_cells(bl._summary_table_html(_df(("X", 0, 0, 0)), NUM))
        assert (total, lines) == (0, [])

    def test_the_separate_columns_are_gone(self):
        out = bl._summary_table_html(_df(("ICI", 1, 2, 3)), NUM)
        for name in ("Java", "TestIM", "Playwright"):
            assert f"<th>{name}</th>" not in out
        assert len(re.findall(r"<th[ >]", out)) == 5          # BU, Total, Automated, Backlog, Coverage

    def test_the_header_carries_the_legend_for_the_frameworks_in_use(self):
        out = bl._summary_table_html(_df(("SV", 0, 306, 653)), NUM)
        nb = " "                  # an icon never wraps away from its name
        assert f'{ICON["TestIM"]}{nb}TestIM · {ICON["Playwright"]}{nb}Playwright' in out
        assert "Java</span>" not in out and f'{ICON["Java"]}{nb}Java' not in out

    def test_each_icon_names_its_framework_for_screen_readers(self):
        out = bl._summary_table_html(_df(("ICI", 1, 2, 3)), NUM)
        for name in ("Java", "TestIM", "Playwright"):
            assert f'aria-label="{name}"' in out

    def test_the_mobile_app_gets_the_same_treatment(self):
        df = pd.DataFrame([{"BU": "Marionnaud", "Scope": "Mobile App", "Total": 100, "Automated": 70,
                            "iOS": 40, "Android": 30, "Backlog": 3,
                            "Coverage %": 70.0, "Coverage excl. Partially %": 70.0}])
        out = bl._summary_table_html(df, ["Total", "Automated", "iOS", "Android", "Backlog"])
        (total, lines), = _auto_cells(out)
        assert total == 70 and lines == [(ICON["iOS"], 40), (ICON["Android"], 30)]

    def test_without_an_automated_column_the_frameworks_stay_columns(self):
        out = bl._summary_table_html(_df(("ICI", 1, 2, 3)), ["Total", "Java", "TestIM"])
        assert "<th>Java</th>" in out and "<th>TestIM</th>" in out and "fwstack" not in out

    def test_a_table_without_frameworks_is_what_it_was(self):
        out = bl._summary_table_html(_df(("ICI", 1, 2, 3)), ["Total", "Automated", "Backlog"])
        assert "fwstack" not in out and "fw-legend" not in out
        assert '<td class="strong">6</td>' in out

    def test_the_frame_is_not_touched(self):
        """The export is the frame itself: its framework columns must survive."""
        df = _df(("ICI", 1, 2, 3))
        before = list(df.columns)
        bl._summary_table_html(df, NUM)
        assert list(df.columns) == before and {"Java", "TestIM", "Playwright"} <= set(df.columns)
        assert {"Java", "TestIM", "Playwright"} <= set(bl._SUMMARY_COLUMNS)


class TestTheIcons:
    def test_one_icon_per_framework_and_no_two_alike(self):
        assert len(set(ICON.values())) == len(ICON)

    def test_the_emoji_selector_keeps_the_text_glyphs_from_winning(self):
        assert ICON["Java"].endswith("️") and ICON["TestIM"].endswith("️")

    def test_the_dashboards_own_logo_is_not_one_of_them(self):
        assert "🧪" not in ICON.values()
