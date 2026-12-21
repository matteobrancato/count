"""Automation save: a per-configuration coefficient turned into effort figures.

The coefficient is a business number the QA team derives from its confirmed
savings and configures in the secrets; the dashboard only multiplies it by the
configurations each BU has today.  What is locked here: where the number is
read from, that nothing is ever invented when it is missing, that a shared
default is never passed off as a BU's own figure, and that the arithmetic uses
the same row counts (configurations) as the rest of the Backlog tab.
"""
from __future__ import annotations

import pandas as pd
import pytest

from src import automation_save as sv

TABLE = {
    "unit": "MD per release cycle",
    "as_of": "2026-09",
    "Drogas": 0.004,
    "The Perfume Shop": "0.0015",
    "Kruidvat": -5,                 # nonsense → not configured
    "Savers": True,                 # booleans are not numbers
    "Superdrug": 0,                 # zero would claim "saves nothing"
    "mobile_app": {"Drogas": 0.01},
}


class TestConfig:
    def test_a_website_bu_is_read_by_name(self):
        cfg = sv.config_for("Drogas", "website", TABLE)
        assert (cfg.coefficient, cfg.unit, cfg.as_of, cfg.is_default) == (
            0.004, "MD per release cycle", "2026-09", False)

    def test_numbers_written_as_text_are_accepted(self):
        assert sv.config_for("The Perfume Shop", "website", TABLE).coefficient == 0.0015

    def test_another_scope_reads_its_own_table(self):
        assert sv.config_for("Drogas", "mobile_app", TABLE).coefficient == 0.01
        assert sv.config_for("The Perfume Shop", "mobile_app", TABLE).coefficient is None

    def test_a_missing_bu_is_not_configured_never_zero(self):
        assert sv.config_for("Trekpleister", "website", TABLE).coefficient is None

    def test_invalid_values_are_not_configured(self):
        for bu in ("Kruidvat", "Savers", "Superdrug"):
            assert sv.config_for(bu, "website", TABLE).coefficient is None, bu

    def test_reserved_keys_and_scope_tables_are_never_bus(self):
        table = {**TABLE, "default": 0.003}
        for name in ("unit", "as_of", "mobile_app"):
            cfg = sv.config_for(name, "website", table)
            assert cfg.is_default, name          # falls through to the default
        assert sv.config_for("default", "website", table).is_default

    def test_the_default_fills_the_bus_without_their_own_and_says_so(self):
        table = {**TABLE, "default": 0.003}
        own = sv.config_for("Drogas", "website", table)
        assert (own.coefficient, own.is_default) == (0.004, False)
        other = sv.config_for("Trekpleister", "website", table)
        assert (other.coefficient, other.is_default) == (0.003, True)

    def test_the_root_default_never_reaches_another_scope(self):
        """Mobile App counts by priority and OS: a website coefficient is not
        its coefficient.  Only the scope's own table (and its own default)."""
        table = {**TABLE, "default": 0.003}
        assert sv.config_for("Trekpleister", "mobile_app", table).coefficient is None
        table["mobile_app"] = {"default": 0.02}
        assert sv.config_for("Trekpleister", "mobile_app", table).coefficient == 0.02

    def test_the_old_time_save_table_is_not_read(self):
        """The first version stored a TOTAL time save per BU.  Read as a
        coefficient, "ICI Paris XL" = 5 would claim 5 MD per configuration —
        tens of thousands of MD.  The new table has a new name on purpose."""
        assert sv.SECRETS_KEY == "automation_coefficient"

    def test_no_secrets_at_all_is_simply_not_configured(self):
        cfg = sv.config_for("Drogas", "website")      # no secrets file in tests
        assert cfg.coefficient is None and cfg.unit == ""


class TestArithmetic:
    def test_the_formula(self):
        """coefficient × all, × automated and × backlog configurations."""
        s = sv.compute(0.005, automated=1_800, backlog=50, total=2_000)
        assert s.effort == pytest.approx(10.0)
        assert s.saved == pytest.approx(9.0)
        assert s.backlog_gain == pytest.approx(0.25)

    def test_saved_over_effort_is_the_coverage(self):
        """Both are the same coefficient times a row count, so their ratio is
        automated ÷ total — the Coverage the row already shows."""
        s = sv.compute(0.004, automated=1_700, backlog=120, total=2_100)
        assert s.saved / s.effort == pytest.approx(1_700 / 2_100)

    def test_a_coefficient_derived_from_a_confirmed_saving_gives_it_back(self):
        """A BU saving 7 MD per release cycle over 1,730 automated
        configurations: the coefficient, written to four significant digits,
        must give the 7 MD back."""
        s = sv.compute(float(f"{7 / 1_730:.4g}"), automated=1_730, backlog=40, total=1_900)
        assert sv.fmt(s.saved) == "7.0"

    def test_nothing_automated_saves_nothing_without_an_error(self):
        s = sv.compute(0.01, automated=0, backlog=17, total=17)
        assert (s.saved, s.effort) == (0.0, pytest.approx(0.17))
        assert sv.fmt(s.saved) == "0"

    def test_figures_read_like_a_report(self):
        assert sv.fmt(145.2) == "145"
        assert sv.fmt(12_345.6) == "12,346"
        assert sv.fmt(9.0) == "9.0"
        assert sv.fmt(11.24) == "11.2"
        assert sv.fmt(0.218) == "0.22"
        assert sv.fmt(0.03) == "0.03"            # never "0.0" for a real figure
        assert sv.fmt(0) == "0"

    def test_coefficients_keep_three_significant_digits(self):
        assert sv.fmt_coefficient(0.004321) == "0.00432"
        assert sv.fmt_coefficient(0.012345) == "0.0123"
        assert sv.fmt_coefficient(0.25) == "0.250"
        assert sv.fmt_coefficient(12) == "12.0"
        assert "e" not in sv.fmt_coefficient(0.0000412)


def _panel(monkeypatch, cfg, s, rows=None) -> str:
    from src.ui import backlog_tab as bl
    monkeypatch.setattr(bl.automation_save, "config_for", lambda bu, scope: cfg)
    return bl._automation_save_html("Drogas", "website", s, rows)


class TestInTheWindow:
    COUNTS = {"automated": 1_800, "backlog": 50, "total": 2_000}

    def test_configured_figures_are_shown_with_their_unit_and_date(self, monkeypatch):
        out = _panel(monkeypatch, sv.Config("MD per release cycle", "2026-09", 0.005),
                     self.COUNTS)
        assert "<small>MD per release cycle, as of 2026-09</small>" in out
        assert "<b>9.0</b><span>of 10.0 manual effort for all tests</span>" in out
        assert "<dt>Backlog would add (50 configurations)</dt><dd>+0.25</dd>" in out
        assert "<dt>Per configuration</dt><dd>0.00500</dd>" in out

    def test_a_default_coefficient_is_labelled_as_such(self, monkeypatch):
        out = _panel(monkeypatch, sv.Config("MD per release cycle", "", 0.003, True),
                     self.COUNTS)
        assert "<dt>Per configuration (default)</dt><dd>0.00300</dd>" in out

    def test_missing_figures_say_so_and_show_no_number(self, monkeypatch):
        out = _panel(monkeypatch, sv.Config("", "", None), self.COUNTS)
        assert "No coefficient configured for Drogas yet" in out
        assert "<dd>" not in out and "panel-figure" not in out


class TestTheSummaryTable:
    """The All-BU table carries the same figure, so the placeholder is visible
    before anyone opens a BU."""

    @staticmethod
    def _display() -> pd.DataFrame:
        return pd.DataFrame([
            {"BU": "Drogas", "Scope": "Website", "Total": 2_000, "Automated": 1_800,
             "Backlog": 50, "Coverage %": 90.0},
            {"BU": "Trekpleister", "Scope": "Website", "Total": 5_000, "Automated": 4_000,
             "Backlog": 0, "Coverage %": 80.0},
        ])

    def test_each_row_uses_its_own_counts(self, monkeypatch):
        from src.ui import backlog_tab as bl
        monkeypatch.setattr(bl.automation_save, "_secrets_table",
                            lambda: {"unit": "MD per release cycle", "Drogas": 0.005})
        saves, unit = bl._summary_saves(self._display(), "website")
        assert unit == "MD per release cycle"
        assert saves["Drogas"].saved == pytest.approx(9.0)
        assert saves["Drogas"].effort == pytest.approx(10.0)
        assert saves["Trekpleister"] is None

    def test_the_column_shows_figures_and_the_placeholder(self):
        from src.ui import backlog_tab as bl
        saves = {"Drogas": sv.compute(0.005, 1_800, 50, 2_000), "Trekpleister": None}
        out = bl._summary_table_html(self._display(), ["Total", "Automated", "Backlog"],
                                     saves=saves, save_unit="MD per release cycle")
        assert "Automation save" in out and "MD per release cycle" in out
        assert ">9.0<" in out and "of 10.0" in out
        assert "Not configured" in out

    def test_no_column_outside_the_big_regression(self):
        from src.ui import backlog_tab as bl
        out = bl._summary_table_html(self._display(), ["Total", "Automated", "Backlog"])
        assert "Automation save" not in out


class TestTheDeviceSplit:
    """Desktop and Mobile: the same coefficient times each device's automated
    configurations, so the two parts always add up to the figure they split."""

    @staticmethod
    def _rows(devices_and_categories):
        return pd.DataFrame([{"case_id": i, "device": d, "category": c}
                             for i, (d, c) in enumerate(devices_and_categories)])

    def test_the_parts_add_up_to_the_whole(self):
        s = sv.compute(0.005, 1_800, 50, 2_000, {"Desktop": 1_200, "Mobile": 600})
        assert dict(s.by_device) == pytest.approx({"Desktop": 6.0, "Mobile": 3.0})
        assert sum(v for _d, v in s.by_device) == pytest.approx(s.saved)

    def test_rows_are_split_by_device(self):
        from src.ui import backlog_tab as bl
        rows = self._rows([("Desktop", "automated"), ("Desktop", "backlog"),
                           ("Mobile", "automated"), ("Mobile", "automated")])
        assert bl._automated_by_device(rows) == {"Desktop": 1, "Mobile": 2}
        # a Mobile App baseline: iOS and Android are mobile, and no desktop line
        mapp = self._rows([("iOS", "automated"), ("Android", "backlog")])
        assert bl._automated_by_device(mapp) == {"Mobile": 1}
        assert bl._automated_by_device(None) == {}

    def test_the_table_shows_one_line_per_device(self):
        from src.ui import backlog_tab as bl
        display = TestTheSummaryTable._display()
        saves = {"Drogas": sv.compute(0.005, 1_800, 50, 2_000,
                                      {"Desktop": 1_200, "Mobile": 600}),
                 "Trekpleister": None}
        out = bl._summary_table_html(display, ["Total", "Automated", "Backlog"],
                                     saves=saves, save_unit="MD per release cycle")
        assert "<i>Desktop</i><b>6.0</b><i>Mobile</i><b>3.0</b>" in out
        assert "of 10.0" in out

    def test_the_window_shows_the_split(self, monkeypatch):
        rows = self._rows([("Desktop", "automated"), ("Mobile", "automated"),
                           ("Mobile", "automated")])
        out = _panel(monkeypatch, sv.Config("MD", "", 0.5),
                     {"automated": 3, "backlog": 0, "total": 3}, rows)
        assert "<b>1.5</b>" in out
        assert "<dt>Desktop</dt><dd>0.5</dd></div><div><dt>Mobile</dt><dd>1.0</dd>" in out

    def test_one_device_is_not_split_into_itself(self, monkeypatch):
        rows = self._rows([("API", "automated")])
        out = _panel(monkeypatch, sv.Config("MD", "", 0.5),
                     {"automated": 1, "backlog": 0, "total": 1}, rows)
        assert "<dt>Mobile</dt>" not in out
