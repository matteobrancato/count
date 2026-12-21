"""Regression tests for the counting rules that produce the dashboard's numbers.

These lock in the business decisions taken with the QA lead — each test states a
rule in the terms it was agreed, so a future refactor that silently changes a
number fails here instead of in front of management.

Run:  pytest -q
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import pandas as pd
import pytest

from src import bu_rules as br
from src import rules_engine as eng
from src.ui import backlog_tab as bl
from src.ui import coverage_tab as cov
from src.ui import data_quality as dq
from src.ui import styles


# ── fixtures: minimal rule stubs shaped like the real ones ───────────────────
@pytest.fixture
def website_rule():
    return SimpleNamespace(
        bu="Drogas", scope="website", suite_id=1,
        countries_filter=["DRG LV"], country_labels={"DRG LV": "LV"},
        status_field_label="Automation Status",
            country_field_label="multi_countries",
    )


@pytest.fixture
def microservices_rule():
    return SimpleNamespace(
        bu="Microservices", scope="next_gen", suite_id=9570,
        countries_filter=["MCH"], country_labels={"MCH": "CH"},
        status_field_label="Automation Status",
            country_field_label="custom_country_coverage",
    )


@pytest.fixture
def mapp_rule():
    return SimpleNamespace(bu="Drogas", scope="mobile_app", suite_id=19110)


def _case(**over):
    """A non-deprecated raw case row with sane defaults."""
    base = {
        "case_id": 1, "suite_id": 1, "labels": ["big_regr_desktop"],
        "type_label": "Functional", "multi_countries": ["DRG LV"],
        "priority_label": "High", "status_Automation Status": "Not automated",
    }
    base.update(over)
    return base


# ── website baseline: device comes from the big_regr labels ──────────────────
class TestWebsiteBaseline:
    def test_both_labels_expand_to_desktop_and_mobile(self, website_rule):
        raw = pd.DataFrame([_case(labels=["big_regr_desktop", "big_regr_mobile"])])
        out = bl._expand_baseline(raw, [website_rule])
        assert sorted(out["device"]) == ["Desktop", "Mobile"]

    def test_single_label_expands_to_one_row(self, website_rule):
        raw = pd.DataFrame([_case(labels=["big_regr_mobile"])])
        out = bl._expand_baseline(raw, [website_rule])
        assert list(out["device"]) == ["Mobile"]

    def test_case_without_baseline_label_is_excluded(self, website_rule):
        raw = pd.DataFrame([_case(labels=[])])
        assert bl._expand_baseline(raw, [website_rule]).empty

    def test_country_without_matching_token_is_excluded(self, website_rule):
        raw = pd.DataFrame([_case(multi_countries=["SOMETHING_ELSE"])])
        assert bl._expand_baseline(raw, [website_rule]).empty


# ── Microservices: API-type cases carry device "API", never Desktop/Mobile ───
class TestMicroservicesApiDevice:
    def test_api_type_collapses_to_single_api_row(self, microservices_rule):
        raw = pd.DataFrame([_case(
            suite_id=9570, type_label="API", country_coverage=["MCH"],
            labels=["big_regr_desktop", "big_regr_mobile"],
        )])
        out = bl._expand_baseline(raw, [microservices_rule])
        assert list(out["device"]) == ["API"]

    def test_non_api_type_keeps_label_devices(self, microservices_rule):
        """A Regression-type case in the microservices suite is NOT forced to API."""
        raw = pd.DataFrame([_case(
            suite_id=9570, type_label="Regression", country_coverage=["MCH"],
            labels=["big_regr_desktop"],
        )])
        out = bl._expand_baseline(raw, [microservices_rule])
        assert list(out["device"]) == ["Desktop"]


# ── Mobile App: priority-based baseline, device = mobile OS ──────────────────
class TestMobileAppBaseline:
    @pytest.mark.parametrize("priority", ["High", "Highest", "highest", " HIGH "])
    def test_high_and_highest_are_in_baseline(self, mapp_rule, priority):
        raw = pd.DataFrame([_case(suite_id=19110, priority_label=priority,
                                  mapp_devices=["iOS"])])
        assert not bl._expand_mapp_baseline(raw, [mapp_rule]).empty

    @pytest.mark.parametrize("priority", ["Medium", "Low", "", None])
    def test_other_priorities_are_excluded(self, mapp_rule, priority):
        raw = pd.DataFrame([_case(suite_id=19110, priority_label=priority,
                                  mapp_devices=["iOS"])])
        assert bl._expand_mapp_baseline(raw, [mapp_rule]).empty

    @pytest.mark.parametrize("os_field", [["iOS"], ["iOS", "Android"], ["Unspecified"], []])
    def test_every_case_runs_on_both_platforms_in_every_market(self, mapp_rule, os_field):
        """The QA team's unit (2026-10-06): case × iOS/Android × market,
        whatever the OS field says (only two BUs filled it)."""
        raw = pd.DataFrame([_case(suite_id=19110, priority_label="High",
                                  mapp_devices=os_field)])
        out = bl._expand_mapp_baseline(raw, [mapp_rule])
        assert sorted(zip(out["country_label"], out["device"])) == [
            ("DRG LT", "Android"), ("DRG LT", "iOS"), ("DRG LV", "Android"), ("DRG LV", "iOS")]

    def test_a_one_market_bu_is_labelled_with_its_name(self, mapp_rule):
        rule = SimpleNamespace(**{**vars(mapp_rule), "bu": "Watsons Turkey"})
        raw = pd.DataFrame([_case(suite_id=9416, priority_label="Highest", mapp_devices=[])])
        out = bl._expand_mapp_baseline(raw, [rule])
        assert sorted(zip(out["country_label"], out["device"])) == [
            ("Watsons Turkey", "Android"), ("Watsons Turkey", "iOS")]

    def test_the_case_status_decides_every_row(self, mapp_rule):
        """Status is case-level: an automated case is automated on every row,
        with no help from the automated set (its rows carry the OS field)."""
        raw = pd.DataFrame([
            _case(case_id=1, suite_id=19110, priority_label="High", mapp_devices=["iOS"],
                  **{"status_Automation Status": "Automated"}),
            _case(case_id=2, suite_id=19110, priority_label="High", mapp_devices=[],
                  **{"status_Automation Status": "Not automated"}),
        ])
        rule = SimpleNamespace(**{**vars(mapp_rule), "status_field_label": "Automation Status"})
        out = bl._classify_expanded(bl._expand_mapp_baseline(raw, [rule]), pd.DataFrame())
        by_case = out.groupby("case_id")["category"].agg(lambda c: sorted(set(c)))
        assert by_case[1] == ["automated"] and by_case[2] == ["backlog"]
        assert (out["case_id"] == 1).sum() == 4


# ── ICI: LU counts only for Highest-priority cases ───────────────────────────
class TestConditionalLuToken:
    TOKENS = ["IPXL NL", "IPXL BE", "IPXL LU"]

    @pytest.mark.parametrize("priority", ["High", "Medium", "Low", None, ""])
    def test_lu_dropped_for_non_highest(self, priority):
        assert br.filter_conditional_tokens(self.TOKENS, priority) == \
            ["IPXL NL", "IPXL BE"]

    @pytest.mark.parametrize("priority", ["Highest", "4 - Highest", "highest"])
    def test_lu_kept_for_highest(self, priority):
        assert br.filter_conditional_tokens(self.TOKENS, priority) == self.TOKENS

    def test_lu_only_case_disappears_when_not_highest(self):
        assert br.filter_conditional_tokens(["IPXL LU"], "High") == []

    def test_other_bus_tokens_are_never_filtered(self):
        for prio in ("High", "Low", None):
            assert br.filter_conditional_tokens(["WTR", "EE"], prio) == ["WTR", "EE"]


# ── classification: automated wins over the status-derived category ──────────
class TestClassification:
    def test_matching_automated_row_becomes_automated(self):
        expanded = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop",
             "_cat_base": "backlog"},
        ])
        auto = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop"},
        ])
        out = bl._classify_expanded(expanded, auto)
        assert list(out["category"]) == ["automated"]

    def test_device_mismatch_does_not_become_automated(self):
        """The bug that made every automated Microservices case show as Unknown:
        baseline said Desktop, the automated set said something else."""
        expanded = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop",
             "_cat_base": "unknown"},
        ])
        auto = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Unspecified"},
        ])
        out = bl._classify_expanded(expanded, auto)
        assert list(out["category"]) == ["unknown"]

    def test_empty_automated_set_keeps_base_category(self):
        expanded = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop",
             "_cat_base": "backlog"},
        ])
        out = bl._classify_expanded(expanded, pd.DataFrame())
        assert list(out["category"]) == ["backlog"]


# ── framework / OS breakdown is scope-appropriate ────────────────────────────
class TestBreakdownColumns:
    def test_mapp_stats_expose_ios_and_android(self):
        expanded = pd.DataFrame([
            {"case_id": 1, "country_label": "Drogas", "device": "iOS",
             "category": "automated"},
            {"case_id": 1, "country_label": "Drogas", "device": "Android",
             "category": "automated"},
            {"case_id": 2, "country_label": "Drogas", "device": "iOS",
             "category": "backlog"},
        ])
        s = bl._stats(expanded, pd.DataFrame())
        assert (s["ios"], s["android"]) == (1, 1)   # automated rows only

    def test_website_stats_keep_java_and_testim_at_zero_without_auto(self):
        expanded = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop",
             "category": "backlog"},
        ])
        s = bl._stats(expanded, pd.DataFrame())
        assert (s["java"], s["testim"]) == (0, 0)


# ── RAG thresholds: one colour must mean one thing everywhere ────────────────
class TestRagThresholds:
    @pytest.mark.parametrize("pct,dot", [
        (100.0, "🟢"), (80.0, "🟢"), (79.9, "🟡"), (60.0, "🟡"),
        (59.9, "🔴"), (0.0, "🔴"),
    ])
    def test_coverage_health_boundaries(self, pct, dot):
        assert styles.coverage_health(pct)[0] == dot

    @pytest.mark.parametrize("pct,dot", [
        (0.0, "🟢"), (3.0, "🟢"), (3.1, "🟡"), (6.0, "🟡"), (6.1, "🔴"),
    ])
    def test_backlog_health_boundaries(self, pct, dot):
        assert styles.backlog_health(pct)[0] == dot


# ── section container-chain detection (Coverage area grouping) ───────────────
class TestContainerChain:
    def test_dominant_root_is_stripped(self):
        paths = pd.Series([f"SD > Area{i}" for i in range(10)])
        assert cov._detect_container_chain(paths) == ["SD"]

    def test_balanced_paths_have_no_container(self):
        paths = pd.Series(["Checkout > A", "PIM > B", "Customer > C", "Search > D"])
        assert cov._detect_container_chain(paths) == []

    def test_empty_input_is_safe(self):
        assert cov._detect_container_chain(pd.Series([], dtype=str)) == []


# ── the two tabs must never disagree on the same BU ──────────────────────────
class TestCoverageAgreesWithBacklog:
    """Coverage's baseline view and the Backlog tab measure the same thing.

    They used to divide differently — Coverage by unique CASES, Backlog by
    expanded ROWS — so one BU read 91.9% on one tab and 95.2% on the other.
    Coverage now consumes the Backlog's own classified rows, so the agreement
    is structural.  These tests fail if anyone reintroduces a second basis.
    """

    @staticmethod
    def _fixture(website_rule):
        """3 cases × 2 countries, one of them automated on both countries."""
        rule = SimpleNamespace(
            bu="Drogas", scope="website", suite_id=1,
            countries_filter=["DRG LV", "DRG LT"],
            country_labels={"DRG LV": "LV", "DRG LT": "LT"},
            status_field_label="Automation Status",
            country_field_label="multi_countries",
        )
        raw = pd.DataFrame([
            _case(case_id=1, multi_countries=["DRG LV", "DRG LT"],
                  section_path="SD > Checkout"),
            _case(case_id=2, multi_countries=["DRG LV", "DRG LT"],
                  section_path="SD > Checkout"),
            _case(case_id=3, multi_countries=["DRG LV"],
                  section_path="SD > Customer"),
        ])
        auto = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop",
             "section_path": "SD > Checkout"},
            {"case_id": 1, "country_label": "LT", "device": "Desktop",
             "section_path": "SD > Checkout"},
        ])
        return raw, auto, [rule]

    def test_headline_rows_and_coverage_match(self, website_rule):
        raw, auto, rules = self._fixture(website_rule)
        # Backlog's numbers
        expanded_bl = bl._classify_expanded(bl._expand_baseline(raw, rules), auto)
        # empty framework frame: the Java/TestIM split is not what's under test
        s = bl._stats(expanded_bl, pd.DataFrame())
        # Coverage's baseline view, from the same inputs
        _nd, _ab, _ids, expanded_cov = cov._baseline_like_backlog(
            raw, auto, rules)

        assert len(expanded_cov) == s["total"] == 5          # 2+2+1 rows
        assert int((expanded_cov["category"] == "automated").sum()) == s["automated"] == 2
        cov_pct = (expanded_cov["category"] == "automated").sum() / len(expanded_cov) * 100
        assert round(cov_pct, 1) == round(s["cov_total"], 1) == 40.0

    def test_per_area_denominator_is_rows_not_cases(self, website_rule):
        raw, auto, rules = self._fixture(website_rule)
        _nd, ab, ids, expanded_cov = cov._baseline_like_backlog(
            raw, auto, rules)
        table, _chain = cov._coverage_table(raw, ab, ids, expanded=expanded_cov)
        checkout = table[table["section"] == "Checkout"].iloc[0]
        # 2 cases × 2 countries = 4 rows (the case basis would have said 2)
        assert int(checkout["total"]) == 4
        assert int(checkout["automated"]) == 2
        assert float(checkout["coverage_pct"]) == 50.0

    def test_without_expanded_frame_the_case_basis_is_kept(self, website_rule):
        """Total / Production Sanity have no row expansion — they must stay on
        the case basis rather than silently borrow the baseline's."""
        raw, auto, rules = self._fixture(website_rule)
        _nd, ab, ids, _exp = cov._baseline_like_backlog(raw, auto, rules)
        table, _chain = cov._coverage_table(raw, ab, ids)
        checkout = table[table["section"] == "Checkout"].iloc[0]
        assert int(checkout["total"]) == 2                   # unique cases
        assert float(checkout["coverage_pct"]) == 50.0       # 1 of 2 cases


# ── Dexter must quote the same numbers the screen shows ──────────────────────
class TestDexterAgreesWithDashboard:
    """The assistant answers from its own snapshot, so its arithmetic has to be
    the dashboard's arithmetic — not merely similar to it."""

    def test_regression_stats_match_the_backlog_tab(self, website_rule):
        raw = pd.DataFrame([
            _case(case_id=1, multi_countries=["DRG LV"]),
            _case(case_id=2, multi_countries=["DRG LV"],
                  **{"status_Automation Status": "Automated"}),
        ])
        auto = pd.DataFrame([
            {"case_id": 2, "country_label": "LV", "device": "Desktop"},
        ])
        expanded = bl._classify_expanded(bl._expand_baseline(raw, [website_rule]), auto)

        from src.ui import chat_assistant as ai
        dexter = ai._regression_stats(expanded)
        tab    = bl._stats(expanded, pd.DataFrame())

        assert dexter["total_rows"]     == tab["total"]
        assert dexter["automated_rows"] == tab["automated"]
        assert dexter["coverage_pct"]   == round(tab["cov_total"], 1) == 50.0

    def test_empty_frame_does_not_divide_by_zero(self):
        from src.ui import chat_assistant as ai
        empty = pd.DataFrame(columns=["case_id", "category"])
        assert ai._regression_stats(empty)["coverage_pct"] == 0.0


# ── Backlog split: work to start vs work to extend ───────────────────────────
class TestBacklogSplit:
    """A case automated for NL but not BE is not the same job as a case nobody
    ever automated.  The first is "Partially Automated", the second "Backlog" —
    and neither may leak into Automated, so Coverage must not move."""

    @staticmethod
    def _rule():
        return SimpleNamespace(
            bu="Drogas", scope="website", suite_id=1,
            countries_filter=["DRG LV", "DRG LT"],
            country_labels={"DRG LV": "LV", "DRG LT": "LT"},
            status_field_label="Automation Status",
            country_field_label="multi_countries",
        )

    def _frames(self):
        rule = self._rule()
        raw = pd.DataFrame([
            # automated on LV only → its LT row is "partially automated"
            _case(case_id=1, multi_countries=["DRG LV", "DRG LT"]),
            # automated nowhere → both rows are real Backlog
            _case(case_id=2, multi_countries=["DRG LV", "DRG LT"]),
        ])
        auto = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop"},
        ])
        return bl._classify_expanded(bl._expand_baseline(raw, [rule]), auto)

    def test_row_of_a_case_automated_elsewhere_is_not_backlog(self):
        exp = self._frames()
        cats = dict(zip(zip(exp["case_id"], exp["country_label"]), exp["category"]))
        assert cats[(1, "LV")] == "automated"
        assert cats[(1, "LT")] == "partially_automated"
        assert cats[(2, "LV")] == "backlog"
        assert cats[(2, "LT")] == "backlog"

    def test_coverage_is_unchanged_by_the_split(self):
        s = bl._stats(self._frames(), pd.DataFrame())
        # 1 automated of 4 rows — the split moved nothing into Automated.
        assert s["automated"] == 1
        assert round(s["cov_total"], 1) == 25.0
        # Partially automated rows stay automatable, so this ratio is untouched.
        assert round(s["cov_automatable"], 1) == 25.0

    def test_categories_still_sum_to_the_total(self):
        s = bl._stats(self._frames(), pd.DataFrame())
        assert (s["automated"] + s["backlog"] + s["partially_automated"]
                + s["to_be_updated"] + s["not_applicable"] + s["unknown"]
                ) == s["total"] == 4

    def test_backlog_shrinks_and_the_difference_is_the_new_bucket(self):
        s = bl._stats(self._frames(), pd.DataFrame())
        assert s["backlog"] == 2            # was 3 before the split
        assert s["partially_automated"] == 1


# ── one device's N/A must not decide the other device's row ──────────────────
class TestDeviceNaStaysOnItsDevice:
    """TPS C4556257, reconciled against a TestRail export in 2026-09: Testim
    Desktop = Automation not applicable, Testim Mobile empty, generic status
    Ready to be automated — and BOTH rows came out N/A, because the Desktop
    field's verdict went into the case-wide mask.  An N/A written for one
    device is a decision about that device only."""

    @staticmethod
    def _rules():
        common = {"bu": "The Perfume Shop", "scope": "website", "suite_id": 1,
                  "countries_filter": ["TPSGB"],
                  "country_labels": {"TPSGB": "UK"}, "type_filter": []}
        return [
            SimpleNamespace(framework="java", status_field_label="Automation Status",
                            country_field_label="multi_countries", **common),
            SimpleNamespace(framework="testim_desktop",
                            status_field_label="Automation Status Testim Desktop",
                            country_field_label="Testim Country Coverage", **common),
            SimpleNamespace(framework="testim_mobile",
                            status_field_label="Automation Status Testim Mobile View",
                            country_field_label="Testim Country Coverage", **common),
        ]

    def _cats(self, generic, desktop, mobile):
        raw = pd.DataFrame([_case(
            case_id=1, multi_countries=["TPSGB"],
            labels=["big_regr_desktop", "big_regr_mobile"],
            **{"status_Automation Status": generic,
               "status_Automation Status Testim Desktop": desktop,
               "status_Automation Status Testim Mobile View": mobile})])
        out = bl._expand_baseline(raw, self._rules())
        return dict(zip(out["device"], out["_cat_base"]))

    def test_a_desktop_na_no_longer_makes_the_mobile_row_na(self):
        cats = self._cats("Ready to be automated", "Automation not applicable", "")
        assert cats == {"Desktop": "not_applicable", "Mobile": "backlog"}

    def test_a_mobile_na_no_longer_makes_the_desktop_row_na(self):
        cats = self._cats("Ready to be automated", "", "Automation not applicable")
        assert cats == {"Desktop": "backlog", "Mobile": "not_applicable"}

    def test_na_on_both_devices_is_still_na_on_both(self):
        cats = self._cats("", "Automation not applicable", "Automation not applicable")
        assert cats == {"Desktop": "not_applicable", "Mobile": "not_applicable"}

    def test_a_generic_na_still_covers_every_device(self):
        """The generic field describes the whole case, so its N/A still does."""
        cats = self._cats("Automation not applicable", "", "")
        assert cats == {"Desktop": "not_applicable", "Mobile": "not_applicable"}

    def test_to_be_updated_is_still_read_from_any_field(self):
        """Out of scope on purpose: "To be updated" beats Automated from ANY
        status field — the settled rule — so it still reaches both rows."""
        cats = self._cats("", "To be updated", "")
        assert cats == {"Desktop": "to_be_updated", "Mobile": "to_be_updated"}


_BOTH_BACKLOG = {"Desktop": "backlog", "Mobile": "backlog"}


class TestNotTakenInChargeSpeaksForTheCase:
    """TPS, 2026-11-04: generic N/A + Testim Desktop "Not automated" gave Desktop
    Backlog and Mobile N/A — one case in two categories (6 cases).  Matteo: "Not
    automated" with nothing further on the other device means the case has not
    been taken in charge yet, so both devices are Backlog."""

    _rules = staticmethod(TestDeviceNaStaysOnItsDevice._rules)

    def _cats(self, generic, desktop, mobile, labels=("big_regr_desktop", "big_regr_mobile"), rules=None):
        raw = pd.DataFrame([_case(
            case_id=1, multi_countries=["TPSGB"], labels=list(labels),
            **{"status_Automation Status": generic,
               "status_Automation Status Testim Desktop": desktop,
               "status_Automation Status Testim Mobile View": mobile})])
        out = bl._expand_baseline(raw, rules or self._rules())
        return dict(zip(out["device"], out["_cat_base"]))

    def test_the_real_tps_shape(self):
        assert self._cats("Automation not applicable", "Not automated", "") == _BOTH_BACKLOG

    def test_it_works_from_the_mobile_field_too(self):
        assert self._cats("Automation not applicable", "", "Not automated") == _BOTH_BACKLOG

    def test_ready_to_be_automated_is_not_taken_in_charge_either(self):
        assert self._cats("Automation not applicable", "Ready to be automated", "") == _BOTH_BACKLOG

    def test_a_field_that_speaks_for_its_device_keeps_it(self):
        cats = self._cats("Automation not applicable", "Not automated", "Automation not applicable")
        assert cats == {"Desktop": "backlog", "Mobile": "not_applicable"}

    def test_an_automated_testim_field_does_not_spread_backlog(self):
        cats = self._cats("Automation not applicable", "Automated UAT", "")
        assert cats["Mobile"] == "not_applicable"

    def test_in_progress_is_taken_in_charge_so_it_does_not_spread(self):
        cats = self._cats("Automation not applicable", "In progress", "")
        assert cats == {"Desktop": "in_progress", "Mobile": "not_applicable"}

    def test_a_playwright_case_is_left_to_the_generic_field(self):
        cats = self._cats("Automation not applicable", "Not automated", "",
                          labels=("big_regr_desktop", "big_regr_mobile", "playwright"))
        assert cats == {"Desktop": "not_applicable", "Mobile": "not_applicable"}

    def test_a_generic_ready_was_already_backlog_on_both(self):
        assert self._cats("Ready to be automated", "Not automated", "") == _BOTH_BACKLOG

    def test_a_bu_without_testim_fields_is_untouched(self):
        java_only = self._rules()[:1]
        cats = self._cats("Automation not applicable", "Not automated", "", rules=java_only)
        assert cats == {"Desktop": "not_applicable", "Mobile": "not_applicable"}

    def test_it_is_still_a_generic_na_when_nothing_is_taken_in_charge(self):
        assert self._cats("Automation not applicable", "", "") == {
            "Desktop": "not_applicable", "Mobile": "not_applicable"}


class TestGenericToBeUpdatedHoldsAgainstTestimNotAutomated:
    """IPXL C6095571, 2026-11-06: generic "To be updated" (the case WAS automated and
    needs maintenance) + Testim Desktop "Not automated" came out Backlog.  Matteo:
    "to be updated".  Testim In progress and N/A still decide their device."""

    _cats = TestNotTakenInChargeSpeaksForTheCase._cats
    _rules = staticmethod(TestDeviceNaStaysOnItsDevice._rules)

    def test_not_automated_on_testim_leaves_it_to_be_updated(self):
        assert self._cats("To be updated", "Not automated", "") == {
            "Desktop": "to_be_updated", "Mobile": "to_be_updated"}

    def test_ready_to_be_automated_on_testim_does_too(self):
        assert self._cats("To be updated", "Ready to be automated", "") == {
            "Desktop": "to_be_updated", "Mobile": "to_be_updated"}

    def test_it_works_from_the_mobile_field(self):
        assert self._cats("To be updated", "", "Not automated") == {
            "Desktop": "to_be_updated", "Mobile": "to_be_updated"}

    def test_testim_in_progress_still_decides_its_device(self):
        assert self._cats("To be updated", "In progress", "") == {
            "Desktop": "in_progress", "Mobile": "to_be_updated"}

    def test_testim_na_still_decides_its_device(self):
        assert self._cats("To be updated", "Automation not applicable", "") == {
            "Desktop": "not_applicable", "Mobile": "to_be_updated"}

    def test_a_generic_backlog_status_is_untouched(self):
        assert self._cats("Ready to be automated", "Not automated", "") == {
            "Desktop": "backlog", "Mobile": "backlog"}

    def test_a_testim_to_be_updated_alone_is_untouched(self):
        assert self._cats("", "To be updated", "") == {
            "Desktop": "to_be_updated", "Mobile": "to_be_updated"}


class TestTpsJavaHasNoTypeFilter:
    """The baseline admits a case by its big_regr label whatever its Type, so a
    Type filter on the rule left non-Regression cases in the denominator with
    no way into the numerator.  TPS C3022045 (Configuration, Automated) was two
    rows no status could ever automate.  ICI already had none."""

    def test_tps_java_reads_every_type(self):
        rule = next(r for r in br.ALL_RULES if r.name == "TPS JAVA")
        assert rule.type_filter == []

    def test_a_configuration_case_now_matches(self, monkeypatch):
        monkeypatch.setattr(eng, "_is_deprecated", lambda case, reg: False)
        monkeypatch.setattr(eng, "_get_country_tokens",
                            lambda case, reg, fld, pid=None: case.get("mc", []))
        reg = SimpleNamespace(
            field=lambda lbl: (SimpleNamespace(system_name="custom_auto",
                                               values_by_id={1: "Automated"})
                               if lbl == "Automation Status" else None),
            status_value_ids=lambda lbl, vals: {1},
            type_id=lambda t: {"Regression": 10, "Configuration": 20}.get(t),
            priority_id_to_label={},
        )
        rule = next(r for r in br.ALL_RULES if r.name == "TPS JAVA")
        ok, tokens = eng._rule_matches(
            {"custom_auto": 1, "type_id": 20, "mc": ["TPSGB"]}, rule, reg,
            project_id=1)
        assert ok and tokens == ["TPSGB"]


# ── a script that exists but is pointed at no country ────────────────────────
class TestToolAutomatedWithoutACountry:
    """Found reviewing ICI with its QA lead on 2026-09-11: 57 Backlog rows over
    28 cases carried "Automated UAT" on Automation Status Testim Desktop.

    A row becomes Automated only once the rules engine can attribute it to a
    country, and every tool reads its OWN country field — TestIM takes
    "Testim Country Coverage", NOT `multi_countries`.  Leave that field empty
    and the rule never matches at all: the case looks automated NOWHERE and
    each of its rows fell into Backlog, which tells a QA lead to go and write a
    script that is already written.  Backlog means "from scratch"; a case whose
    tool field says Automated is "extend the one that exists"."""

    @staticmethod
    def _rules():
        java = SimpleNamespace(
            bu="ICI Paris XL", scope="website", suite_id=1, framework="java",
            status_field_label="Automation Status",
            automated_values=["Automated"],
            countries_filter=["IPXL NL", "IPXL BE"],
            country_labels={"IPXL NL": "NL", "IPXL BE": "BE"},
            country_field_label="multi_countries", type_filter=[])
        testim = SimpleNamespace(
            bu="ICI Paris XL", scope="website", suite_id=1,
            framework="testim_desktop",
            status_field_label="Automation Status Testim Desktop",
            automated_values=["Automated UAT"],
            countries_filter=["IPXL NL", "IPXL BE"],
            country_labels={"IPXL NL": "NL", "IPXL BE": "BE"},
            # The field the automation is attributed BY — and the one that is
            # empty on all 28 cases, which is the whole bug.
            country_field_label="Testim Country Coverage", type_filter=[])
        return [java, testim]

    def _frames(self, **extra_cols):
        countries = ["IPXL NL", "IPXL BE"]
        raw = pd.DataFrame([
            # A Testim script EXISTS, but nothing says which country it covers,
            # so the rules engine returned no automated row for this case.
            _case(case_id=1, multi_countries=countries,
                  **{"status_Automation Status": "Ready to be automated",
                     "status_Automation Status Testim Desktop": "Automated UAT",
                     **extra_cols}),
            # Automated nowhere and claiming nothing: real Backlog, stays Backlog.
            _case(case_id=2, multi_countries=countries,
                  **{"status_Automation Status": "Ready to be automated",
                     "status_Automation Status Testim Desktop": "",
                     **extra_cols}),
        ])
        # EMPTY on purpose — that is exactly what the rules engine produces here.
        return bl._classify_expanded(bl._expand_baseline(raw, self._rules()),
                                     pd.DataFrame())

    def test_a_case_with_a_script_is_not_called_backlog(self):
        exp = self._frames()
        cats = dict(zip(zip(exp["case_id"], exp["country_label"]),
                        exp["category"]))
        assert cats[(1, "NL")] == "partially_automated"
        assert cats[(1, "BE")] == "partially_automated"

    def test_a_case_with_nothing_anywhere_is_still_backlog(self):
        """The category has to keep meaning something."""
        exp = self._frames()
        cats = dict(zip(zip(exp["case_id"], exp["country_label"]),
                        exp["category"]))
        assert cats[(2, "NL")] == "backlog"
        assert cats[(2, "BE")] == "backlog"

    def test_coverage_does_not_move(self):
        """THE property that makes this safe to ship mid-review: both
        categories are non-automated, so the numerator and the denominator are
        untouched and every published percentage stays where it was."""
        s = bl._stats(self._frames(), pd.DataFrame())
        assert s["automated"] == 0
        assert s["cov_total"] == 0.0
        assert s["cov_automatable"] == 0.0

    def test_the_rows_only_move_between_the_two_buckets(self):
        s = bl._stats(self._frames(), pd.DataFrame())
        assert s["backlog"] == 2                # was 4 before
        assert s["partially_automated"] == 2
        assert (s["automated"] + s["backlog"] + s["partially_automated"]
                + s["to_be_updated"] + s["not_applicable"] + s["unknown"]
                ) == s["total"] == 4

    def test_another_bus_status_field_does_not_rescue_a_row(self):
        """The same trap `_read_status_cols` exists for: TestRail custom fields
        are global, so an ICI case can carry a value in Automation Status SD.
        A field no rule of this BU reads must not speak for its rows."""
        exp = self._frames(**{"status_Automation Status SD": "Automated"})
        cats = dict(zip(zip(exp["case_id"], exp["country_label"]),
                        exp["category"]))
        assert cats[(2, "NL")] == "backlog"     # SD says Automated; irrelevant
        assert cats[(2, "BE")] == "backlog"

    def test_to_be_updated_is_left_alone(self):
        """Only Backlog and Unknown move.  "To be updated" already means a
        script exists and is stale, and it deliberately outranks Automated."""
        raw = pd.DataFrame([
            _case(case_id=1, multi_countries=["IPXL NL", "IPXL BE"],
                  **{"status_Automation Status": "To be updated",
                     "status_Automation Status Testim Desktop": "Automated UAT"}),
        ])
        exp = bl._classify_expanded(bl._expand_baseline(raw, self._rules()),
                                    pd.DataFrame())
        assert set(exp["category"]) == {"to_be_updated"}


# ── the export behind a tile must match the tile ─────────────────────────────
class TestTileExports:
    """Each tile offers a CSV of the rows behind its number.  If the two ever
    disagree the feature is worse than useless — it hands a QA lead a file that
    contradicts the screen."""

    @staticmethod
    def _setup(monkeypatch):
        rule = SimpleNamespace(
            bu="Drogas", scope="website", suite_id=1,
            countries_filter=["DRG LV", "DRG LT"],
            country_labels={"DRG LV": "LV", "DRG LT": "LT"},
            status_field_label="Automation Status",
            country_field_label="multi_countries",
        )
        raw = pd.DataFrame([
            _case(case_id=1, title="A", section_path="SD > X", url="u1"),
            _case(case_id=2, title="B", section_path="SD > X", url="u2"),
            _case(case_id=3, title="C", section_path="SD > Y", url="u3",
                  **{"status_Automation Status": "Automation not applicable"}),
        ])
        auto = pd.DataFrame([
            {"case_id": 1, "country_label": "LV", "device": "Desktop"},
        ])
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, auto, [rule]))
        return bl._classify_expanded(bl._expand_baseline(raw, [rule]), auto)

    def test_every_export_matches_its_tile(self, monkeypatch):
        exp = self._setup(monkeypatch)
        s = bl._stats(exp, pd.DataFrame())
        for cat, _label in bl._EXPORT_CATEGORIES:
            expected = s["total"] if cat == "total" else s.get(cat, 0)
            assert len(bl._category_rows(exp, cat, "website")) == expected, cat

    def test_export_carries_a_testrail_link_per_row(self, monkeypatch):
        exp = self._setup(monkeypatch)
        rows = bl._category_rows(exp, "backlog", "website")
        assert "TestRail Link" in rows.columns
        assert rows["TestRail Link"].notna().all()
        assert rows["Case ID"].str.startswith("C").all()

    def test_empty_category_yields_no_file(self, monkeypatch):
        exp = self._setup(monkeypatch)
        assert bl._category_rows(exp, "to_be_updated", "website").empty
        assert bl._category_rows(pd.DataFrame(), "backlog", "website").empty


class TestExportEvidence:
    """The export carries the TestRail fields the decision was made from, and
    the "Decided By" column must agree with the row's category — quoting
    "Automated UAT" next to a row that is not automated would make the file
    contradict the number it is supposed to justify."""

    @staticmethod
    def _setup(monkeypatch):
        rule = SimpleNamespace(
            bu="ICI Paris XL", scope="website", suite_id=1,
            countries_filter=["IPXL NL", "IPXL BE"],
            country_labels={"IPXL NL": "NL", "IPXL BE": "BE"},
            status_field_label="Automation Status",
            country_field_label="multi_countries",
        )
        raw = pd.DataFrame([
            {"case_id": 1, "suite_id": 1, "labels": ["big_regr_desktop"],
             "type_label": "Functional",
             "multi_countries": ["IPXL NL", "IPXL BE"],
             "country_coverage": ["IPXL NL"], "priority_label": "High",
             "device": "Both", "title": "t", "section_path": "SD",
             "url": "u", "automation_tool": None,
             "status_Automation Status": "Ready to be automated",
             "status_Automation Status Testim Desktop": "Automated UAT",
             "status_Automation Status Testim Mobile View": None},
            {"case_id": 2, "suite_id": 1, "labels": ["big_regr_desktop"],
             "type_label": "Functional",
             "multi_countries": ["IPXL NL", "IPXL BE"],
             "country_coverage": [], "priority_label": "High",
             "device": "Desktop", "title": "t2", "section_path": "SD",
             "url": "u2", "automation_tool": None,
             "status_Automation Status": "Blocked",
             "status_Automation Status Testim Desktop": None,
             "status_Automation Status Testim Mobile View": None},
        ])
        auto = pd.DataFrame([
            {"case_id": 1, "country_label": "NL", "device": "Desktop"},
        ])
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, auto, [rule]))
        return bl._classify_expanded(bl._expand_baseline(raw, [rule]), auto)

    def test_carries_the_testrail_decision_fields(self, monkeypatch):
        rows = bl._category_rows(self._setup(monkeypatch), "total", "website")
        for col in ("Automation Status", "Automation Status Testim Desktop",
                    "Country Coverage", "Countries counted for this BU",
                    "Labels", "Priority", "Type", "Decided By", "Deciding Value"):
            assert col in rows.columns, col

    def test_decision_column_agrees_with_the_category(self, monkeypatch):
        rows = bl._category_rows(self._setup(monkeypatch), "total", "website")
        by = {(r["Case ID"], r["Country"]): (r["Category"], r["Decided By"],
                                             r["Deciding Value"])
              for _, r in rows.iterrows()}
        # automated → the field that actually says "automated"
        cat, field, value = by[("C1", "NL")]
        assert cat == "Automated" and value == "Automated UAT"
        # partially automated → NOT an automated value, but the coverage reason
        cat, field, value = by[("C1", "BE")]
        assert cat == "Partially Automated"
        assert "coverage" in field.lower()
        assert value not in _STATUS_AUTO_FOR_TEST
        # backlog → the blocking status, from the field that carries it
        cat, field, value = by[("C2", "NL")]
        assert (cat, field, value) == ("Backlog", "Automation Status", "Blocked")


_STATUS_AUTO_FOR_TEST = {"Automated", "Automated DEV", "Automated UAT",
                         "Automated Prod"}


# ── Coverage: readable labels and honest TestRail links ──────────────────────
class TestCoverageSectionLinks:
    """A row of the coverage table can span several TestRail sections, because
    the label is the path cut at the chosen depth.  Linking such a row would
    land the reader on an arbitrary one of them, so those rows carry no link."""

    @staticmethod
    def _frame():
        # Two top-level branches, so the container detector strips only "SD":
        # with a single branch it would treat that level as a container too and
        # every row would already be a leaf.
        rows = [{"case_id": i, "section_path": "SD > Content > [DRG] Analytics",
                 "section_id": 11, "suite_id": 7} for i in range(1, 4)]
        rows += [{"case_id": i, "section_path": "SD > Content > [DRG] SEO",
                  "section_id": 12, "suite_id": 7} for i in range(4, 7)]
        rows += [{"case_id": i, "section_path": "SD > Checkout > [DRG] Cart",
                  "section_id": 21, "suite_id": 7} for i in range(7, 10)]
        return pd.DataFrame(rows)

    @staticmethod
    def _patch_base(monkeypatch):
        from types import SimpleNamespace

        from src import testrail_client as tr
        monkeypatch.setattr(
            tr.TestRailCredentials, "from_secrets",
            staticmethod(lambda: SimpleNamespace(base_url="https://x.testrail.io")),
        )

    def test_single_section_rows_get_a_link(self, monkeypatch):
        self._patch_base(monkeypatch)
        table, _chain = cov._coverage_table(
            self._frame(), pd.DataFrame(columns=["section_path", "device"]),
            {1}, depth_offset=2)
        assert (table["section_url"].str.startswith("https://x.testrail.io")).all()
        assert "group_id=11" in " ".join(table["section_url"])

    def test_rows_spanning_several_sections_get_none(self, monkeypatch):
        self._patch_base(monkeypatch)
        # depth 0 collapses Analytics + SEO into one "Content" row (two
        # sections → no link), while "Checkout" is still a single section and
        # keeps its link.  The point is the discrimination, not blanket silence.
        table, _chain = cov._coverage_table(
            self._frame(), pd.DataFrame(columns=["section_path", "device"]),
            {1}, depth_offset=0)
        url = dict(zip(table["section"], table["section_url"]))
        assert url["Content"] == ""
        assert url["Checkout"].endswith("group_id=21")

    def test_area_label_is_the_leaf_of_the_path(self, monkeypatch):
        self._patch_base(monkeypatch)
        table, _chain = cov._coverage_table(
            self._frame(), pd.DataFrame(columns=["section_path", "device"]),
            {1}, depth_offset=2)
        assert {"[DRG] Analytics", "[DRG] SEO", "[DRG] Cart"} <= set(table["area"])
        # the full path survives for sorting, colours and the tooltip
        assert all(" > " in v for v in table["section"])

    def test_chart_uses_the_short_label_and_keeps_its_height(self, monkeypatch):
        self._patch_base(monkeypatch)
        table, _chain = cov._coverage_table(
            self._frame(), pd.DataFrame(columns=["section_path", "device"]),
            {1}, depth_offset=2)
        spec = cov._build_coverage_bar(table, cov._area_color_map(table)).to_dict()
        enc = spec["layer"][0]["encoding"]
        # The short label is a DATA column, not an axis expression: an axis
        # `labelExpr` collapses a step-height chart to zero height (measured:
        # the bars vanished entirely).
        assert enc["y"]["field"] == "_label"
        assert "labelExpr" not in enc["y"]["axis"]
        assert spec["height"] == {"step": 26}
        # No href channel: Streamlit's embed renders no links for it, so a
        # clickable-looking bar would do nothing.
        assert "href" not in enc

    def test_chart_survives_a_frame_without_links(self):
        table = pd.DataFrame([{"section": "A", "total": 2, "desktop": 1,
                               "mobile": 0, "unspecified": 0, "automated": 1,
                               "auto_unique": 1, "coverage_pct": 50.0}])
        cov._build_coverage_bar(table, {"A": "#000"}).to_dict()   # must not raise


class TestFrameworkPrecedence:
    """Playwright is the third generation of tooling (Java → Testim →
    Playwright).  A test can carry more than one, so each row is attributed to
    the NEWEST framework covering it.

    The property that matters: precedence RELABELS rows, it never adds or
    removes them, so Total / Automated / Backlog / Coverage cannot move.
    """

    @staticmethod
    def _raw(*labelled):
        return pd.DataFrame([
            {"case_id": cid, "labels": labels}
            for cid, labels in labelled
        ])

    @staticmethod
    def _auto(*rows):
        return pd.DataFrame([
            {"case_id": cid, "country_label": country,
             "device": device, "framework": fw}
            for cid, country, device, fw in rows
        ])

    def test_two_bus_on_the_same_case_keep_their_own_frameworks(self):
        """KV and TP share suite 722 and both call their Dutch rows NL: a TP
        Java row must not take the TestIM of KV's row on the same case."""
        auto = pd.DataFrame([
            {"bu": "Kruidvat", "case_id": 1, "country_label": "NL", "device": "Desktop",
             "framework": "testim_desktop"},
            {"bu": "Trekpleister", "case_id": 1, "country_label": "NL", "device": "Desktop",
             "framework": "java"},
        ])
        out = eng._apply_framework_precedence(auto, self._raw((1, ["big_regr_desktop"])))
        assert out["framework"].tolist() == ["testim_desktop", "java"]

    def test_label_promotes_java_to_playwright(self):
        out = eng._apply_framework_precedence(
            self._auto((1, "NL", "Desktop", "java")),
            self._raw((1, ["big_regr_desktop", "playwright"])))
        assert list(out["framework"]) == ["playwright"]

    def test_label_matched_case_insensitively(self):
        out = eng._apply_framework_precedence(
            self._auto((1, "NL", "Desktop", "testim_desktop")),
            self._raw((1, ["Playwright"])))
        assert list(out["framework"]) == ["playwright"]

    def test_without_the_label_nothing_moves(self):
        auto = self._auto((1, "NL", "Desktop", "java"),
                          (2, "BE", "Desktop", "testim_desktop"))
        out  = eng._apply_framework_precedence(auto, self._raw((1, ["big_regr_desktop"])))
        assert list(out["framework"]) == ["java", "testim_desktop"]

    def test_testim_wins_over_java_on_the_same_row(self):
        out = eng._apply_framework_precedence(
            self._auto((1, "NL", "Desktop", "java"),
                       (1, "NL", "Desktop", "testim_desktop")),
            self._raw((1, ["big_regr_desktop"])))
        assert set(out["framework"]) == {"testim_desktop"}

    def test_precedence_is_per_row_not_per_case(self):
        """A Mobile row that only Java covers stays Java even when the case is
        also automated with Testim on Desktop — otherwise the Mobile framework
        split would credit a tool that never ran there."""
        out = eng._apply_framework_precedence(
            self._auto((1, "NL", "Desktop", "java"),
                       (1, "NL", "Desktop", "testim_desktop"),
                       (1, "NL", "Mobile",  "java")),
            self._raw((1, ["big_regr_desktop", "big_regr_mobile"])))
        by_device = dict(zip(out["device"], out["framework"]))
        assert by_device == {"Desktop": "testim_desktop", "Mobile": "java"}

    def test_mobile_app_is_never_relabelled(self):
        """Mobile App has its own tooling field; a stray label must not move it
        into the website framework split."""
        out = eng._apply_framework_precedence(
            self._auto((1, "NL", "iOS", "mobile_app")),
            self._raw((1, ["playwright"])))
        assert list(out["framework"]) == ["mobile_app"]

    def test_row_count_and_membership_are_untouched(self):
        auto = self._auto((1, "NL", "Desktop", "java"),
                          (1, "NL", "Desktop", "testim_desktop"),
                          (2, "BE", "Mobile",  "testim_mobile"),
                          (3, "FR", "Desktop", "java"))
        out  = eng._apply_framework_precedence(
            auto, self._raw((1, ["playwright"]), (2, ["big_regr_mobile"])))
        assert len(out) == len(auto)
        keys = ["case_id", "country_label", "device"]
        assert (out[keys].values == auto[keys].values).all()

    def test_empty_inputs_are_safe(self):
        assert eng._apply_framework_precedence(
            pd.DataFrame(), pd.DataFrame()).empty


class TestPlaywrightMigrationCheck:
    """The label makes a case count as Playwright; a STATUS field is what makes
    it count as automated.  When the two disagree the case is invisible
    everywhere else, so the hygiene panel is the only place it can surface."""

    @staticmethod
    def _raw(rows):
        return pd.DataFrame(rows)

    def test_flags_label_without_automated_status(self):
        out = dq._playwright_migration(self._raw([
            {"case_id": 1, "title": "t", "labels": ["playwright"], "url": "",
             "status_Automation Status": "To be automated"}]))
        assert list(out["case_id"]) == [1]
        assert "no automated status" in out.iloc[0]["problem"]

    def test_flags_leftover_testim_status(self):
        out = dq._playwright_migration(self._raw([
            {"case_id": 2, "title": "t", "labels": ["playwright"], "url": "",
             "status_Automation Status": "Automated",
             "status_Automation Status Testim Desktop": "Automated"}]))
        assert list(out["case_id"]) == [2]
        assert "Testim" in out.iloc[0]["problem"]

    def test_clean_migration_is_not_flagged(self):
        assert dq._playwright_migration(self._raw([
            {"case_id": 3, "title": "t", "labels": ["playwright"], "url": "",
             "status_Automation Status": "Automated",
             "status_Automation Status Testim Desktop": None}])).empty

    def test_silent_until_the_migration_starts(self):
        assert dq._playwright_migration(self._raw([
            {"case_id": 4, "title": "t", "labels": ["big_regr_desktop"],
             "url": "", "status_Automation Status": "Automated"}])).empty


class TestFrameworkCardSelection:
    """Only frameworks that carry rows get a card — a tile reading 0 is a label
    that lies, and Watsons (100% TestIM) had one sitting next to every number."""

    @staticmethod
    def _s(java=0, testim=0, playwright=0):
        return {"java": java, "u_java": java,
                "testim": testim, "u_testim": testim,
                "playwright": playwright, "u_playwright": playwright}

    def test_zero_frameworks_are_dropped(self):
        assert [n for n, _, _ in bl._framework_cards(self._s(testim=1336))] == ["TestIM"]

    def test_all_three_when_all_present(self):
        assert [n for n, _, _ in
                bl._framework_cards(self._s(java=5, testim=3, playwright=2))] == [
                    "Java", "TestIM", "Playwright"]

    def test_order_is_oldest_to_newest(self):
        assert [n for n, _, _ in
                bl._framework_cards(self._s(java=1, playwright=1))] == ["Java", "Playwright"]

    def test_mobile_app_shows_no_framework_section(self):
        """MAPP rows carry the `mobile_app` framework, so all three counters are
        zero — the caller drops the whole section rather than print zeros."""
        assert bl._framework_cards(self._s()) == []

    def test_counts_are_carried_through(self):
        assert bl._framework_cards({"java": 0, "u_java": 0,
                                    "testim": 1336, "u_testim": 731,
                                    "playwright": 0, "u_playwright": 0}) == [
            ("TestIM", 1336, 731)]


class TestSummaryTableScopeColumn:
    """The scope radio already filters the table to one scope, so the Scope
    column repeats one value on every row.  It is dropped in that case and kept
    only when a view genuinely mixes scopes."""

    @staticmethod
    def _df(scopes):
        return pd.DataFrame([
            {"BU": f"BU{i}", "Scope": sc, "Total": 10, "Automated": 5,
             "Backlog": 2, "Coverage %": 50.0}
            for i, sc in enumerate(scopes)
        ])

    _NUM = ["Total", "Automated", "Backlog"]

    def test_single_scope_drops_the_column(self):
        out = bl._summary_table_html(self._df(["Website", "Website"]), self._NUM)
        assert "scope-pill" not in out
        assert ">Scope<" not in out

    def test_mixed_scopes_keep_the_column(self):
        out = bl._summary_table_html(
            self._df(["Website", "Microservices"]), self._NUM)
        assert out.count("scope-pill") == 2
        assert ">Scope<" in out

    def test_header_and_body_cell_counts_agree(self):
        """A dropped header with a kept cell (or the reverse) shifts every number
        one column to the side — the worst possible failure for this table."""
        for scopes in (["Website", "Website"], ["Website", "Microservices"]):
            out  = bl._summary_table_html(self._df(scopes), self._NUM)
            head, body = out.split("<tbody>")
            # "<th" also matches inside "<thead" — anchor on the tag boundary.
            n_th = len(re.findall(r"<th[ >]", head))
            for row in body.split("<tr")[1:]:
                assert row.count("<td") == n_th


class TestUnknownRowsOfAutomatedCase:
    """The status field is per CASE, the country coverage per COUNTRY.  A case
    automated in 3 of its 5 countries leaves 2 rows the case-level field cannot
    describe: it says "Automated", which is not a backlog value, so they used to
    fall through to Unknown.  They are Partially Automated — the case IS
    automated, just not there.

    Modelled on the real Marionnaud case: baseline RO/IT/CZ/SK/HU from
    multi_countries, automated CZ/SK/HU from Java Country Coverage.
    """

    @staticmethod
    def _expanded(countries, base="unknown"):
        return pd.DataFrame([
            {"case_id": 1, "country_label": c, "device": "Desktop",
             "_cat_base": base} for c in countries
        ])

    @staticmethod
    def _auto(countries):
        return pd.DataFrame([
            {"case_id": 1, "country_label": c, "device": "Desktop"}
            for c in countries
        ])

    def test_uncovered_countries_become_partially_automated(self):
        out = bl._classify_expanded(
            self._expanded(["RO", "IT", "CZ", "SK", "HU"]),
            self._auto(["CZ", "SK", "HU"]))
        by_country = dict(zip(out["country_label"], out["category"]))
        assert by_country == {"CZ": "automated", "SK": "automated",
                              "HU": "automated",
                              "RO": "partially_automated",
                              "IT": "partially_automated"}

    def test_unknown_survives_when_the_case_is_automated_nowhere(self):
        """Kruidvat / Watsons shape: the automated set is empty for this case, so
        nothing explains the rows and Unknown is the honest answer."""
        out = bl._classify_expanded(
            self._expanded(["BE", "NL"]),
            pd.DataFrame(columns=["case_id", "country_label", "device"]))
        assert set(out["category"]) == {"unknown"}

    def test_backlog_split_still_works(self):
        out = bl._classify_expanded(
            self._expanded(["BE", "NL"], base="backlog"), self._auto(["NL"]))
        by_country = dict(zip(out["country_label"], out["category"]))
        assert by_country == {"NL": "automated", "BE": "partially_automated"}

    def test_other_categories_are_untouched(self):
        """N/A and To Update must NOT be swallowed by the split — they are
        decisions, not gaps."""
        exp = pd.DataFrame([
            {"case_id": 1, "country_label": "NL", "device": "Desktop",
             "_cat_base": "unknown"},
            {"case_id": 1, "country_label": "BE", "device": "Desktop",
             "_cat_base": "not_applicable"},
            {"case_id": 1, "country_label": "FR", "device": "Desktop",
             "_cat_base": "to_be_updated"},
        ])
        out = bl._classify_expanded(exp, self._auto(["NL"]))
        by_country = dict(zip(out["country_label"], out["category"]))
        assert by_country == {"NL": "automated", "BE": "not_applicable",
                              "FR": "to_be_updated"}

    def test_total_still_equals_the_sum_of_categories(self):
        exp = self._expanded(["RO", "IT", "CZ", "SK", "HU"])
        out = bl._classify_expanded(exp, self._auto(["CZ", "SK", "HU"]))
        assert len(out) == len(exp)
        assert int(out["category"].value_counts().sum()) == 5


class TestCoverageExcludingPartial:
    """Third figure on the detail line: Coverage with the partial gaps taken out
    of the baseline.  The Backlog stays in — a test nobody ever automated is
    real missing coverage, not a gap in an existing script."""

    _COLS = ["case_id", "country_label", "device", "category"]

    @classmethod
    def _expanded(cls, cats):
        return pd.DataFrame([
            {"case_id": i, "country_label": "NL", "device": "Desktop",
             "category": c} for i, c in enumerate(cats)
        ], columns=cls._COLS)

    def _stats(self, cats):
        return bl._stats(self._expanded(cats),
                         pd.DataFrame(columns=bl._AUTO_SLIM_COLS))

    def test_partial_gaps_leave_the_denominator(self):
        # 1 automated, 1 partially, 2 backlog → 1/3, not 1/4
        s = self._stats(["automated", "partially_automated",
                         "backlog", "backlog"])
        assert s["cov_total"] == pytest.approx(25.0)
        assert s["cov_ex_partial"] == pytest.approx(100 / 3)

    def test_backlog_still_counts_in_full(self):
        """Trekpleister's shape: no partial gaps, huge backlog — the figure must
        NOT flatter it."""
        s = self._stats(["automated"] + ["backlog"] * 3)
        assert s["cov_ex_partial"] == pytest.approx(s["cov_total"])

    def test_matches_the_marionnaud_numbers(self):
        cats = (["automated"] * 3421 + ["backlog"] * 240
                + ["partially_automated"] * 1419 + ["to_be_updated"] * 80
                + ["not_applicable"] * 14 + ["unknown"] * 604)
        s = self._stats(cats)
        assert s["total"] == 5778
        assert s["cov_total"]      == pytest.approx(59.2, abs=0.05)
        assert s["cov_ex_partial"] == pytest.approx(78.5, abs=0.05)

    def test_no_division_by_zero(self):
        """A BU with a declared baseline but no rows in it."""
        assert self._stats([])["cov_ex_partial"] == 0.0


class TestDeferredTileDownloads:
    """The CSV is produced by a callable Streamlit runs only on click, instead
    of six ready-made files held in memory per BU.  Two things must survive
    that move: the bytes, and the row count in the button's label — which now
    comes from the tile's own number rather than from counting newlines in a
    file that no longer exists at render time.
    """

    @staticmethod
    def _setup(monkeypatch):
        rule = SimpleNamespace(
            bu="Drogas", scope="website", suite_id=1,
            countries_filter=["DRG LV", "DRG LT"],
            country_labels={"DRG LV": "LV", "DRG LT": "LT"},
            status_field_label="Automation Status",
            country_field_label="multi_countries",
        )
        raw = pd.DataFrame([
            _case(case_id=1, title="A", section_path="SD > X", url="u1"),
            _case(case_id=2, title="B", section_path="SD > X", url="u2"),
            _case(case_id=3, title="C", section_path="SD > Y", url="u3",
                  **{"status_Automation Status": "Automation not applicable"}),
        ])
        auto = pd.DataFrame([{"case_id": 1, "country_label": "LV",
                              "device": "Desktop"}])
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, auto, [rule]))
        exp = bl._classify_expanded(bl._expand_baseline(raw, [rule]), auto)
        return exp, bl._evidence_frame(exp, "website")

    def test_nothing_is_serialised_until_the_callable_runs(self, monkeypatch):
        _exp, ev = self._setup(monkeypatch)
        calls = []
        original = pd.DataFrame.to_csv

        def _spy(self, *a, **k):
            calls.append(1)
            return original(self, *a, **k)

        monkeypatch.setattr(pd.DataFrame, "to_csv", _spy)
        writer = bl._csv_writer(ev, "backlog")
        assert calls == []          # building the writer must cost nothing
        writer()
        assert calls == [1]

    def test_bytes_match_the_eager_implementation(self, monkeypatch):
        _exp, ev = self._setup(monkeypatch)
        for cat, _label in bl._EXPORT_CATEGORIES:
            sub = ev if cat == "total" else ev[ev["_cat"] == cat]
            eager = sub.drop(columns=["_cat"]).to_csv(index=False).encode("utf-8")
            assert bl._csv_writer(ev, cat)() == eager, cat

    def test_row_count_equals_the_tile_number(self, monkeypatch):
        """The label says "Download the N rows behind X"; N is now the tile's
        own figure, so it has to equal the rows actually in the file."""
        exp, ev = self._setup(monkeypatch)
        s = bl._stats(exp, pd.DataFrame())
        for cat, _label in bl._EXPORT_CATEGORIES:
            tile_n = s["total"] if cat == "total" else s.get(cat, 0)
            if not tile_n:
                continue
            payload = bl._csv_writer(ev, cat)()
            assert payload.count(b"\n") - 1 == tile_n, cat

    def test_the_frame_is_captured_not_looked_up(self, monkeypatch):
        """The callable runs outside the script run, so it must not depend on a
        cache lookup that may miss there."""
        _exp, ev = self._setup(monkeypatch)
        writer = bl._csv_writer(ev, "backlog")

        def _boom(*a, **k):                      # any data reload would raise
            raise AssertionError("the writer reloaded the pipeline on click")

        monkeypatch.setattr(bl, "_backlog_data", _boom)
        monkeypatch.setattr(bl, "_load_scope", _boom)
        assert writer()                          # must still produce the file


class TestAutomatedProdIsAutomated:
    """"Automated Prod" is an automated case that also runs in production sanity
    (Matteo, 2026-11-11).  The Java rules of seven BUs left it out while the
    Backlog baseline kept it in, so such a case read Partially Automated."""

    JAVA = ("KV JAVA", "TKP JAVA", "IPXL JAVA", "SD JAVA", "SV JAVA",
            "TPS JAVA", "DRG ALL")

    def test_one_list_for_every_rule_and_the_baseline(self):
        for rule in br.ALL_RULES:
            assert set(rule.automated_values) == set(bl._STATUS_AUTO), rule.name
        assert "Automated Prod" in bl._STATUS_AUTO

    @staticmethod
    def _registry(field_label):
        from src.field_resolver import FieldMeta, FieldRegistry
        values = {1: "Automated", 2: "Automated Prod", 3: "Not automated"}
        meta = FieldMeta(system_name="custom_status", label=field_label, type_id=6,
                         values_by_id=values,
                         ids_by_label={v.lower(): k for k, v in values.items()})
        return FieldRegistry(fields_by_label={field_label.lower(): meta},
                             fields_by_system={"custom_status": meta})

    @pytest.mark.parametrize("name", JAVA)
    def test_each_java_rule_admits_an_automated_prod_case(self, name, monkeypatch):
        rule = next(r for r in br.ALL_RULES if r.name == name)
        assert rule.framework == "java" and not rule.labels_filter
        monkeypatch.setattr(eng, "_is_deprecated", lambda case, reg: False)
        monkeypatch.setattr(eng, "_get_country_tokens",
                            lambda case, reg, fld, pid=None: list(rule.countries_filter))
        reg = self._registry(rule.status_field_label)
        prod, _ = eng._rule_matches({"custom_status": 2}, rule, reg, project_id=1)
        manual, _ = eng._rule_matches({"custom_status": 3}, rule, reg, project_id=1)
        assert prod and not manual


class TestWtrTestimCountryFallback:
    """Reconciling Watsons Turkey against a TestRail export (2026-09): eight
    cases read Automated UAT on Testim with "Testim Country Coverage" left
    blank, and the matcher — which reads countries from that field only —
    returned no row for any of them.  Fourteen rows out of the count.

    WTR is the one BU where falling back to multi_countries is safe: it has a
    single country, so a blank field cannot mean anything but TR.  Marionnaud
    and ICI deliberately have no fallback, and must keep not having one."""

    @staticmethod
    def _reg():
        return SimpleNamespace(
            field=lambda lbl: (SimpleNamespace(system_name="custom_td",
                                               values_by_id={1: "Automated UAT"})
                               if lbl == "Automation Status Testim Desktop" else None),
            status_value_ids=lambda lbl, vals: {1},
            type_id=lambda t: None,
            priority_id_to_label={},
        )

    @pytest.fixture(autouse=True)
    def _fields(self, monkeypatch):
        monkeypatch.setattr(eng, "_is_deprecated", lambda case, reg: False)
        # Each field returns what the case holds under that field's label.
        monkeypatch.setattr(eng, "_get_country_tokens",
                            lambda case, reg, fld, pid=None: case.get(fld, []))

    @staticmethod
    def _rule(name="WTR TESTIM DESKTOP"):
        return next(r for r in br.ALL_RULES if r.name == name)

    def _match(self, tcc, mc, name="WTR TESTIM DESKTOP"):
        case = {"custom_td": 1, "Testim Country Coverage": tcc,
                "multi_countries": mc}
        return eng._rule_matches(case, self._rule(name), self._reg(),
                                 project_id=1)

    def test_a_blank_coverage_field_falls_back_to_multi_countries(self):
        ok, tokens = self._match([], ["WTR", "WTR_SPR"])
        assert ok and set(tokens) == {"WTR", "WTR_SPR"}

    def test_a_filled_coverage_field_is_taken_at_its_word(self):
        """The fallback is for a BLANK field only.  Whatever is written there
        is the statement of coverage, even when it names no WTR token."""
        ok, _ = self._match(["LT", "LV"], ["WTR"])
        assert not ok

    def test_the_normal_path_is_unchanged(self):
        ok, tokens = self._match(["WTR"], ["WTR", "WTR_SPR"])
        assert ok and tokens == ["WTR"]

    def test_a_shared_case_naming_another_bus_country_fails_closed(self):
        """7544 is shared.  A blank Testim field on a WTR + LT/LV case is as
        likely to be Drogas' script as Turkey's — crediting it to WTR would
        count work this BU may not own."""
        ok, _ = self._match([], ["WTR", "LT", "LV"])
        assert not ok

    def test_both_devices_get_the_fallback(self):
        rule = self._rule("WTR TESTIM MOBILE")
        assert rule.country_fallback_field_label == "multi_countries"

    def test_multi_country_bus_still_have_no_fallback(self):
        """Where a coverage field says WHICH of several countries a script
        covers, the baseline's list must never stand in for it."""
        for r in br.ALL_RULES:
            if r.bu in ("Marionnaud", "ICI Paris XL", "The Perfume Shop",
                        "Kruidvat", "Trekpleister", "Drogas"):
                assert r.country_fallback_field_label is None, r.name

    def test_no_other_bu_gained_a_fallback(self):
        with_fallback = {r.bu for r in br.ALL_RULES
                         if r.country_fallback_field_label}
        assert with_fallback == {"Watsons Turkey"}


class TestPlaywrightLabelGate:
    """Four BUs (Kruidvat, Trekpleister, Marionnaud, Watsons) do NOT read the
    generic "Automation Status" — their automation lives in BU-specific fields.
    A Playwright case, which is marked with that generic field plus the
    `playwright` label, therefore needs a rule of its own on those BUs, and that
    rule MUST be gated on the label: without the gate it would also admit legacy
    cases whose generic field is filled but whose automation the BU never ran.
    """

    @staticmethod
    def _reg():
        return SimpleNamespace(
            field=lambda lbl: (SimpleNamespace(system_name="custom_auto",
                                               values_by_id={1: "Automated"})
                               if lbl == "Automation Status" else None),
            status_value_ids=lambda lbl, vals: {1},
            type_id=lambda t: None,
            priority_id_to_label={},
        )

    @pytest.fixture(autouse=True)
    def _no_network(self, monkeypatch):
        monkeypatch.setattr(eng, "_is_deprecated", lambda case, reg: bool(case.get("dep")))
        monkeypatch.setattr(eng, "_get_country_tokens",
                            lambda case, reg, fld, pid=None: case.get("mc", []))

    def _match(self, monkeypatch, labels, case=None, project_id=1):
        monkeypatch.setattr(eng, "_get_labels", lambda c, pid: labels)
        rule = next(r for r in br.ALL_RULES if r.name == "Kruidvat PLAYWRIGHT")
        return eng._rule_matches(case or {"custom_auto": 1, "mc": ["KVBE"]},
                                 rule, self._reg(), project_id=project_id)

    def test_labelled_case_is_automated(self, monkeypatch):
        ok, tokens = self._match(monkeypatch, ["big_regr_desktop", "playwright"])
        assert ok and tokens == ["KVBE"]

    def test_legacy_case_without_the_label_is_rejected(self, monkeypatch):
        """The Kruidvat case that started all of this: "Automation Status" =
        Automated, but that field is not what automates a KV case."""
        ok, _ = self._match(monkeypatch, ["big_regr_desktop"])
        assert not ok

    def test_label_is_matched_case_insensitively(self, monkeypatch):
        ok, _ = self._match(monkeypatch, ["Playwright"])
        assert ok

    def test_gate_fails_closed_without_a_project(self, monkeypatch):
        """If labels cannot be resolved we reject: admitting a case whose
        membership we could not verify is the harmful direction."""
        ok, _ = self._match(monkeypatch, ["playwright"], project_id=None)
        assert not ok

    def test_rules_without_the_gate_never_resolve_labels(self, monkeypatch):
        """Regression guard: every other rule goes through the same matcher and
        must behave exactly as before — no label lookup, no new rejection."""
        def _boom(*a, **k):
            raise AssertionError("a rule with no labels_filter resolved labels")

        monkeypatch.setattr(eng, "_get_labels", _boom)
        rule = next(r for r in br.ALL_RULES if r.name == "KV JAVA")
        reg  = SimpleNamespace(
            field=lambda lbl: (SimpleNamespace(system_name="custom_auto",
                                               values_by_id={1: "Automated"})
                               if lbl == "Automation Status KV SPR" else None),
            status_value_ids=lambda lbl, vals: {1},
            type_id=lambda t: None, priority_id_to_label={},
        )
        ok, _ = eng._rule_matches({"custom_auto": 1, "mc": ["KVBE"]}, rule,
                                  reg, project_id=1)
        assert ok

    def test_every_gapped_bu_has_a_playwright_rule(self):
        """The four BUs whose rules never read "Automation Status" are exactly
        the ones that need a Playwright rule — and no other BU gets a duplicate.
        """
        website = [r for r in br.ALL_RULES if r.scope != "mobile_app"]
        reads_generic = {r.bu for r in website
                         if r.status_field_label == "Automation Status"
                         and not r.labels_filter}
        gapped = {r.bu for r in website} - reads_generic
        assert {r.bu for r in website if r.framework == "playwright"} == gapped

    def test_playwright_rules_gate_on_the_label_and_match_their_siblings(self):
        for r in br.ALL_RULES:
            if r.framework != "playwright":
                continue
            assert r.labels_filter == [br.PLAYWRIGHT_LABEL], r.name
            siblings = {t for s in br.ALL_RULES if s.bu == r.bu
                        and s.framework != "playwright" and s.scope != "mobile_app"
                        for t in s.countries_filter}
            assert set(r.countries_filter) == siblings, r.name

    def test_which_country_field_each_playwright_rule_reads(self):
        """`multi_countries` is the field the BASELINE is expanded from, so a
        Playwright rule reading it can never produce an automated row without a
        baseline row to land on.

        Marionnaud is the deliberate exception: its countries come from
        per-framework coverage fields, which NARROW multi_countries rather than
        replace it — the case is scoped to a country, the coverage field says
        whether automation actually runs there.  A token present in the coverage
        field but absent from multi_countries is therefore a data-entry error,
        not a row: it has no baseline to attach to and Data Quality is where it
        surfaces.  Spelled out per BU so that changing one is a decision, not a
        side effect."""
        assert {r.bu: r.country_field_label for r in br.ALL_RULES
                if r.framework == "playwright"} == {
            "Kruidvat":     "multi_countries",
            "Trekpleister": "multi_countries",
            "Watsons Turkey":  "multi_countries",
            "Watsons Ukraine": "multi_countries",
            "Marionnaud":   "Playwright Country Coverage",
        }


class TestPlaywrightCountryCoverageResolves:
    """The rule names the field by its UI label; TestRail may answer to either
    that or to the system name it was created under
    (`custom_playwright_country_coverage`).  Betting the rule on exactly one of
    them is what silently emptied "Smaller NR", and an empty country field here
    means every Marionnaud Playwright row quietly disappears."""

    @staticmethod
    def _reg(known_as: str):
        from src.field_resolver import FieldMeta, FieldRegistry, _norm
        meta = FieldMeta(system_name="custom_playwright_country_coverage",
                         label="Playwright Country Coverage", type_id=12,
                         values_by_id={7: "MFR", 8: "MCH"}, ids_by_label={})
        reg = FieldRegistry()
        if known_as == "label":
            reg.fields_by_label[_norm("Playwright Country Coverage")] = meta
        else:
            reg.fields_by_system["custom_playwright_country_coverage"] = meta
        return reg

    @pytest.mark.parametrize("known_as", ["label", "system"])
    def test_the_tokens_come_back_either_way(self, known_as):
        case = {"custom_playwright_country_coverage": [7, 8]}
        assert eng._get_country_tokens(
            case, self._reg(known_as), "Playwright Country Coverage") == ["MFR", "MCH"]

    def test_an_unknown_field_yields_no_tokens_rather_than_raising(self):
        from src.field_resolver import FieldRegistry
        assert eng._get_country_tokens(
            {"custom_playwright_country_coverage": [7]},
            FieldRegistry(), "Playwright Country Coverage") == []


class TestEveryBUIsWiredIntoEverySurface:
    """Adding a BU means touching more than bu_rules: the selector's display
    order and Dexter's alias table key off the BU NAME.  Miss one and nothing
    errors — the BU just silently sorts to the bottom of the selector, or
    Dexter cannot map its short name.  These are the guards that turn that
    into a failing test instead."""

    def test_the_global_filter_lists_every_website_bu(self):
        from src.ui.global_filter import _BU_ORDER
        assert set(br.WEBSITE_BUS) <= set(_BU_ORDER), \
            sorted(set(br.WEBSITE_BUS) - set(_BU_ORDER))

    def test_every_alias_names_a_bu_that_exists(self):
        """A rename that misses this table leaves Dexter mapping a code to a
        BU the snapshot no longer contains."""
        known = {r.bu for r in br.ALL_RULES}
        assert set(br.BU_ALIASES) <= known, sorted(set(br.BU_ALIASES) - known)

    def test_no_alias_names_two_bus(self):
        """A hint mapping one code to several BUs tells Dexter nothing — this
        is why the shared "EE" is not in the table."""
        seen: dict[str, str] = {}
        for bu, aliases in br.BU_ALIASES.items():
            for a in aliases:
                assert a.lower() not in seen, (a, seen.get(a.lower()), bu)
                seen[a.lower()] = bu

    def test_dexter_reads_the_aliases_from_the_table(self):
        """The prompt used to carry a hand-written copy, and it had already
        drifted (WUA vs WTCUA).  Every alias must reach the prompt from here."""
        from src.ui.chat_assistant import _SYSTEM_INSTRUCTION
        for bu, aliases in br.BU_ALIASES.items():
            for a in aliases:
                assert f"{a}={bu}" in _SYSTEM_INSTRUCTION, (a, bu)

    def test_no_display_order_names_a_bu_that_does_not_exist(self):
        """A stale name is how a rename half-lands: the old entry keeps its
        slot and the renamed BU falls to the end."""
        from src.ui.global_filter import _BU_ORDER as gf
        known = set(br.WEBSITE_BUS) | {r.bu for r in br.ALL_RULES}
        assert set(gf) <= known, sorted(set(gf) - known)


class TestWatsonsUkraineIsItsOwnBU:
    """Watsons Ukraine is a BU, not a country of Watsons Turkey.  The thing
    that must never happen is the two pooling: separate suites are what keeps
    their baselines, their coverage and their runs apart."""

    def test_it_is_a_website_bu(self):
        assert "Watsons Ukraine" in br.WEBSITE_BUS

    def test_it_shares_no_suite_with_turkey(self):
        ua = {r.suite_id for r in br.rules_for_bu("Watsons Ukraine")}
        tr_ = {r.suite_id for r in br.rules_for_bu("Watsons Turkey")}
        assert ua == {39694, 39695}        # website + mobile app
        assert not (ua & tr_), sorted(ua & tr_)

    def test_testim_and_playwright_only(self):
        assert {r.framework for r in br.rules_for_bu("Watsons Ukraine", "website")} == \
            {"testim_desktop", "testim_mobile", "playwright"}

    def test_playwright_reads_the_shared_field_behind_the_label(self):
        pw = next(r for r in br.rules_for_bu("Watsons Ukraine")
                  if r.framework == "playwright")
        assert pw.status_field_label == "Automation Status"
        assert pw.labels_filter == [br.PLAYWRIGHT_LABEL]

    def test_the_country_is_a_UA_token_in_multi_countries(self):
        """EVERY rule, TestIM included.  `_testim_pair` defaults to "Testim
        Country Coverage" — correct for Turkey, wrong here: Ukraine carries its
        country in multi_countries, and the default would have hunted for UA in
        a field that does not hold it, leaving every TestIM case un-automated."""
        for r in br.rules_for_bu("Watsons Ukraine", "website"):
            assert r.countries_filter == ["UA"], r.name
            assert r.country_labels == {"UA": "UA"}, r.name
            assert r.country_field_label == "multi_countries", r.name

    def test_UA_reaches_the_screen_with_a_country_name(self):
        """Every other BU shows a country name; a bare code would read as a bug."""
        from src.ui.backlog_tab import COUNTRY_NAMES
        assert COUNTRY_NAMES.get("UA") == "Ukraine"

    def test_it_has_a_mobile_app_suite_of_its_own(self):
        mapp = [r for r in br.rules_for_bu("Watsons Ukraine", "mobile_app")]
        assert [r.suite_id for r in mapp] == [39695]
        assert "Watsons Ukraine" in br.MOBILE_APP_BUS

    def test_microservices_can_reach_ukraine(self):
        """The global token map is read by the Microservices rule alone, so a
        missing token there means Microservices under-reports Ukraine rather
        than erroring."""
        assert br.ALL_COUNTRY_TOKENS.get("UA") == "UA"
        ng = next(r for r in br.ALL_RULES if r.bu == "Microservices")
        assert "UA" in ng.countries_filter

    def test_turkey_kept_its_suite_and_code_through_the_rename(self):
        assert {r.suite_id for r in br.rules_for_bu("Watsons Turkey", "website")} == {7544}
        assert "WTR" in br.BU_ALIASES["Watsons Turkey"]


class TestMarionnaudUnifiedStatusField:
    """MRN folded its four per-country-group status fields into the shared
    "Automation Status" (2026-08).  What used to separate the frameworks was a
    field each; it is now a label each, with the countries each framework
    actually covers read from its own coverage field.  TestIM was never used on
    this BU."""

    def _mrn(self):
        return {r.framework: r for r in br.rules_for_bu("Marionnaud", "website")}

    def test_the_two_frameworks_and_nothing_else(self):
        assert set(self._mrn()) == {"java", "playwright"}

    def test_both_read_the_one_unified_status_field(self):
        for fw, rule in self._mrn().items():
            assert rule.status_field_label == "Automation Status", fw

    def test_the_label_is_the_only_thing_telling_them_apart(self):
        mrn = self._mrn()
        assert mrn["java"].labels_filter == [br.JAVA_LABEL]
        assert mrn["playwright"].labels_filter == [br.PLAYWRIGHT_LABEL]
        # Same field, same automated values: without the gate each rule would
        # sweep in the other framework's cases wholesale.
        assert mrn["java"].automated_values == mrn["playwright"].automated_values

    def test_each_framework_reads_its_own_country_coverage(self):
        mrn = self._mrn()
        assert mrn["java"].country_field_label == "Java Country Coverage"
        assert mrn["playwright"].country_field_label == "Playwright Country Coverage"

    def test_no_country_fallback(self):
        """The coverage field IS the statement of where automation runs.  A
        fallback to multi_countries would report a country as automated on the
        strength of the case merely being scoped to it."""
        for fw, rule in self._mrn().items():
            assert rule.country_fallback_field_label is None, fw

    def test_both_cover_every_marionnaud_country(self):
        """One field and one country source per framework means one rule per
        framework — the MFR / SPR split went with the fields that caused it."""
        mrn = self._mrn()
        assert set(mrn["java"].countries_filter) == set(mrn["playwright"].countries_filter)
        assert {mrn["java"].country_labels[t] for t in mrn["java"].countries_filter} == {
            "FR", "CH", "AT", "RO", "IT", "CZ", "SK", "HU"}


class TestToUpdateBeatsAutomated:
    """The tool fields say whether a script EXISTS; "To be updated" is written
    when the test itself changed.  A script that no longer matches its test is
    work to do, not coverage — so the flag wins, whichever field carries it.

    Modelled on the ICI reconciliation: 57 cases whose `Automation Status` says
    "To be updated" while Testim has them automated.  The QA lead's TestRail
    filter counted them, the dashboard did not.
    """

    @staticmethod
    def _exp(rows):
        return pd.DataFrame([
            {"case_id": i, "country_label": "NL", "device": "Desktop",
             "_cat_base": b} for i, b in enumerate(rows, start=1)
        ])

    @staticmethod
    def _auto(ids):
        return pd.DataFrame([{"case_id": i, "country_label": "NL",
                              "device": "Desktop"} for i in ids])

    def test_flagged_row_stays_to_update_even_when_automated(self):
        out = bl._classify_expanded(self._exp(["to_be_updated"]), self._auto([1]))
        assert out["category"].tolist() == ["to_be_updated"]

    def test_automated_still_wins_over_everything_else(self):
        out = bl._classify_expanded(
            self._exp(["unknown", "backlog", "not_applicable"]),
            self._auto([1, 2, 3]))
        assert set(out["category"]) == {"automated"}

    def test_unautomated_flagged_row_is_unchanged(self):
        out = bl._classify_expanded(self._exp(["to_be_updated"]), self._auto([]))
        assert out["category"].tolist() == ["to_be_updated"]

    def test_maintenance_is_still_visible(self):
        """Moving the row out of Automated must not lose the fact that a script
        exists — otherwise To Update cannot tell maintenance from new work."""
        out = bl._classify_expanded(
            self._exp(["to_be_updated", "to_be_updated"]), self._auto([1]))
        s = bl._stats(out, pd.DataFrame(columns=bl._AUTO_SLIM_COLS))
        assert s["to_be_updated"] == 2
        assert s["tbu_automated"] == 1

    def test_total_still_equals_the_sum_of_categories(self):
        out = bl._classify_expanded(
            self._exp(["to_be_updated", "unknown", "backlog", "not_applicable"]),
            self._auto([1, 2]))
        s = bl._stats(out, pd.DataFrame(columns=bl._AUTO_SLIM_COLS))
        assert s["total"] == 4
        assert (s["automated"] + s["backlog"] + s["partially_automated"]
                + s["to_be_updated"] + s["not_applicable"] + s["unknown"]) == 4

    def test_coverage_falls_and_automatable_denominator_does_not(self):
        """The row moves between two categories that were BOTH automatable, so
        only the numerator changes — Coverage drops, the denominator holds."""
        before = bl._classify_expanded(self._exp(["unknown"] * 4), self._auto([1, 2, 3, 4]))
        after  = bl._classify_expanded(
            self._exp(["to_be_updated"] + ["unknown"] * 3), self._auto([1, 2, 3, 4]))
        empty  = pd.DataFrame(columns=bl._AUTO_SLIM_COLS)
        b, a = bl._stats(before, empty), bl._stats(after, empty)
        assert b["cov_total"] == 100.0 and a["cov_total"] == 75.0
        assert b["total"] == a["total"] == 4
        # automatable = auto + backlog + partial + to-update — unchanged
        assert a["automated"] + a["to_be_updated"] == b["automated"]

    def test_stats_survives_a_frame_without_the_flag(self):
        """`_stats` is also called on frames built without `_classify_expanded`
        (Coverage tab, tests) — it must not require the column."""
        df = pd.DataFrame([{"case_id": 1, "country_label": "NL",
                            "device": "Desktop", "category": "to_be_updated"}])
        assert bl._stats(df, pd.DataFrame(columns=bl._AUTO_SLIM_COLS))["tbu_automated"] == 0


class TestCoverageExPartialInSummary:
    """In the All-BU table the bar, the colour and the big figure are on
    coverage EXCLUDING the partial gaps; the coverage over the whole baseline —
    the one every other surface shows — sits underneath in grey.

    The header names the big number, so neither can be misread, and the grey
    line is what lets a reader reconcile the table with the Coverage tab."""

    @staticmethod
    def _df(rows):
        out = []
        for bu, total, auto, partial in rows:
            out.append({"BU": bu, "Scope": "Website", "Total": total,
                        "Automated": auto, "Backlog": total - auto - partial,
                        "Partially Automated": partial,
                        "Coverage %": round(auto / total * 100, 1),
                        "Coverage excl. Partially %":
                            round(auto / (total - partial) * 100, 1)})
        return pd.DataFrame(out)

    _NUM = ["Total", "Automated", "Backlog", "Partially Automated"]

    def test_the_bar_is_on_the_ex_partial_figure(self):
        html_ = self._html([("ICI", 5713, 4472, 318)])
        bar = html_[html_.index("cov-fill"):html_.index("cov-ex")]
        assert "82.9%" in bar and "78.3%" not in bar

    def test_the_whole_baseline_figure_stays_visible(self):
        """Without it the table could not be reconciled with the Coverage tab."""
        html_ = self._html([("ICI", 5713, 4472, 318)])
        assert "cov-ex" in html_ and "78.3%" in html_

    def test_the_second_figure_says_what_it_is(self):
        """A bare second percentage under the headline reads as a typo."""
        assert "incl. Partially <b style=" in self._html([("ICI", 5713, 4472, 318)])

    def test_the_second_figure_wears_its_own_verdict(self):
        """Marionnaud leads in green without its partial gaps and is amber over
        everything it has to cover: in grey, that read as a footnote."""
        from src.ui.styles import COLORS, health_ink
        html_ = self._html([("Marionnaud", 5518, 3709, 1241)])
        assert ">86.7%<" in html_ and f"color:{health_ink(COLORS['success'])}" in html_
        second = html_[html_.index("cov-ex"):]
        assert f"color:{health_ink(COLORS['warning'])}'>67.2%" in second

    def test_the_header_names_the_big_number(self):
        assert "Coverage excl. Partially" in self._html([("ICI", 5713, 4472, 318)])

    def test_the_colour_follows_the_ex_partial_figure(self):
        """ICI is amber on the real coverage and green without the gaps — the
        verdict must match the number it sits next to."""
        from src.ui.styles import coverage_health
        green = coverage_health(82.9)[1]
        assert green in self._html([("ICI", 5713, 4472, 318)])

    def test_one_line_only_when_they_agree(self):
        html_ = self._html([("Watsons Turkey", 1535, 1336, 0)])
        assert "cov-ex" not in html_ and "87.0%" in html_

    def test_missing_column_falls_back_to_the_real_coverage(self):
        """Older cached payloads and the Mobile App summary have no such column:
        the table must then behave exactly as it did before."""
        df = self._df([("ICI", 5713, 4472, 318)]).drop(
            columns=["Coverage excl. Partially %"])
        html_ = bl._summary_table_html(df, self._NUM)
        assert "cov-ex" not in html_ and "78.3%" in html_

    def _html(self, rows):
        return bl._summary_table_html(self._df(rows), self._NUM)


class TestUnknownReasons:
    """The Unknown export has to say WHY, or it is just the same number in a
    file.  Each reason is modelled on a case diagnosed against live TestRail
    data, and the strings are stable because they are the grouping key of the
    summary sheet — the whole point being that one fix clears a batch."""

    @staticmethod
    def _wire(monkeypatch, bu, case, country="NL", device="Desktop"):
        exp = pd.DataFrame([{"case_id": case["case_id"], "country_label": country,
                             "device": device, "category": "unknown"}])
        raw = pd.DataFrame([case])
        rules = [r for r in br.ALL_RULES if r.bu == bu and r.scope == "website"]
        monkeypatch.setattr(bl, "_backlog_data",
                            lambda: (pd.DataFrame(), {(bu, "website"): exp}, {}))
        monkeypatch.setattr(bl, "_load_scope",
                            lambda scope: (raw, pd.DataFrame(), rules))
        return dq._unknown_detail(bu, "website")

    def test_automated_in_a_field_the_bu_does_not_read(self, monkeypatch):
        """The Kruidvat case: "Automation Status" = Automated, but KV is decided
        by "Automation Status KV SPR"."""
        out = self._wire(monkeypatch, "Kruidvat", {
            "case_id": 4849997, "title": "Below MOV", "url": "u",
            "status_Automation Status": "Automated",
            "multi_countries": ["KVBE", "KVN"], "labels": ["big_regr_desktop"]})
        # KV *does* read "Automation Status", but only through the Playwright
        # rule, which is gated on the `playwright` label this case has not got.
        assert out.iloc[0]["Reason"] == dq._R_MISSING_LABEL
        assert "playwright" in out.iloc[0]["Evidence"]

    def test_automated_in_a_field_no_rule_reads(self, monkeypatch):
        """Trekpleister is decided by "Automation Status TP"; a value parked in
        the MFR field is read by nobody here."""
        out = self._wire(monkeypatch, "Trekpleister", {
            "case_id": 7, "title": "x", "url": "u",
            "status_Automation Status MFR": "Automated",
            "multi_countries": ["TP"], "labels": ["big_regr_desktop"]})
        assert out.iloc[0]["Reason"] == dq._R_WRONG_FIELD
        assert "Automation Status TP" in out.iloc[0]["Evidence"]

    def test_country_field_left_empty(self, monkeypatch):
        """The Watsons case: Testim automated, Testim Country Coverage empty."""
        out = self._wire(monkeypatch, "Watsons Turkey", {
            "case_id": 2708290, "title": "Delivery address", "url": "u",
            "status_Automation Status Testim Desktop": "Automated UAT",
            "multi_countries": ["WTR"], "testim_country_coverage": [],
            "labels": ["big_regr_desktop"]}, country="TR")
        assert out.iloc[0]["Reason"] == dq._R_COUNTRY_EMPTY
        assert "Testim Country Coverage" in out.iloc[0]["Evidence"]

    def test_country_field_covers_another_country(self, monkeypatch):
        """The Marionnaud case: automated and labelled java, but Java Country
        Coverage names CH while this row is France."""
        out = self._wire(monkeypatch, "Marionnaud", {
            "case_id": 4850869, "title": "eGiftcard", "url": "u",
            "status_Automation Status": "Automated",
            "java_country_coverage": ["MCH"],
            "multi_countries": ["MFR", "MCH"],
            "labels": ["big_regr_desktop", "java"]},
            country="FR")
        assert out.iloc[0]["Reason"] == dq._R_COUNTRY_MISS
        assert "MCH" in out.iloc[0]["Evidence"]

    def test_marionnaud_automated_without_its_framework_label(self, monkeypatch):
        """The migration's own failure mode: the status field is filled but the
        case never got a `java` or `playwright` label, so no rule claims it."""
        out = self._wire(monkeypatch, "Marionnaud", {
            "case_id": 4850870, "title": "Checkout", "url": "u",
            "status_Automation Status": "Automated",
            "java_country_coverage": ["MFR"],
            "multi_countries": ["MFR"], "labels": ["big_regr_desktop"]},
            country="FR")
        assert out.iloc[0]["Reason"] == dq._R_MISSING_LABEL

    def test_no_status_at_all(self, monkeypatch):
        out = self._wire(monkeypatch, "Kruidvat", {
            "case_id": 1, "title": "x", "url": "u",
            "multi_countries": ["KVN"], "labels": ["big_regr_desktop"]})
        assert out.iloc[0]["Reason"] == dq._R_NO_STATUS

    def test_evidence_columns_are_carried(self, monkeypatch):
        out = self._wire(monkeypatch, "Kruidvat", {
            "case_id": 1, "title": "x", "url": "https://tr/1",
            "status_Automation Status": "Automated",
            "multi_countries": ["KVN"], "labels": ["big_regr_desktop"]})
        for col in ("Case ID", "Country", "Device", "Reason", "Evidence",
                    "multi_countries", "Testim Country Coverage", "TestRail Link"):
            assert col in out.columns, col

    def test_summary_groups_and_ranks(self):
        detail = pd.DataFrame([{"Case ID": f"C{i}", "Reason": r}
                               for i, r in enumerate(["A"] * 7 + ["B"] * 3)])
        g = dq._unknown_reason_summary(detail)
        assert g.iloc[0]["Reason"] == "A" and g.iloc[0]["Rows"] == 7
        assert g.iloc[0]["Share of rows"] == "70.0%"

    def test_workbook_is_deferred_and_has_both_sheets(self, monkeypatch):
        import io

        import openpyxl
        calls = []
        monkeypatch.setattr(dq, "_unknown_detail",
                            lambda bu, sc: calls.append(1) or pd.DataFrame(
                                [{"Case ID": "C1", "Reason": "A"}]))
        build = dq._unknown_workbook("Kruidvat", "website")
        assert calls == []                      # nothing built until clicked
        wb = openpyxl.load_workbook(io.BytesIO(build()))
        assert wb.sheetnames == ["Reasons", "Rows"]


class TestProdSanityBaseline:
    """An independent baseline that may overlap the regression one: a case with
    both labels is counted in BOTH.  "100 automated, 5 of them prod sanity"
    reads 100 and 5 — the 5 are not taken out of the 100."""

    @staticmethod
    def _rule():
        return SimpleNamespace(
            bu="Drogas", scope="website", suite_id=1,
            countries_filter=["DRG LV"], country_labels={"DRG LV": "LV"},
            status_field_label="Automation Status",
            country_field_label="multi_countries")

    def test_regression_expansion_is_untouched(self):
        """The parameter defaults to the regression baseline — same rows, same
        order, byte for byte."""
        raw = pd.DataFrame([_case(case_id=1), _case(case_id=2)])
        a = bl._expand_baseline(raw, [self._rule()])
        b = bl._expand_baseline(raw, [self._rule()], member_label=None)
        assert a.equals(b)

    def test_membership_comes_from_the_new_label(self):
        raw = pd.DataFrame([
            _case(case_id=1, labels=["big_regr_desktop"]),
            _case(case_id=2, labels=["big_regr_desktop", "prod_sanity"]),
        ])
        out = bl._expand_baseline(raw, [self._rule()],
                                  member_label="prod_sanity")
        assert set(out["case_id"]) == {2}

    def test_the_sanity_device_comes_from_the_device_field(self):
        """The prod_sanity label is device-blind, so the Device field decides,
        even when the case also carries big_regr labels (2026-10-20); the
        regression baseline keeps reading its labels."""
        raw = pd.DataFrame([_case(case_id=1, device="Desktop",
                                  labels=["big_regr_desktop", "big_regr_mobile",
                                          "prod_sanity"])])
        regr = bl._expand_baseline(raw, [self._rule()])
        ps   = bl._expand_baseline(raw, [self._rule()], member_label="prod_sanity")
        assert sorted(regr["device"]) == ["Desktop", "Mobile"]
        assert list(ps["device"]) == ["Desktop"]

    def test_a_prod_sanity_only_case_falls_back_to_the_device_field(self):
        """No big_regr label to read, so the TestRail Device field decides."""
        raw = pd.DataFrame([_case(case_id=1, labels=["prod_sanity"],
                                  device="Both")])
        out = bl._expand_baseline(raw, [self._rule()],
                                  member_label="prod_sanity")
        assert sorted(out["device"]) == ["Desktop", "Mobile"]

    def test_regression_ignores_a_prod_sanity_only_case(self):
        """The guarantee that nothing above can move: a case carrying only the
        new label must not appear in the regression baseline."""
        raw = pd.DataFrame([_case(case_id=1, labels=["prod_sanity"],
                                  device="Both")])
        assert bl._expand_baseline(raw, [self._rule()]).empty

    def test_the_run_reports_nothing_until_the_label_exists(self, monkeypatch):
        monkeypatch.setattr(bl, "_prod_sanity_data",
                            lambda: (pd.DataFrame(), {}, {}))
        summary, _e, _a = bl._run_data(bl.RUN_PS, "website")
        assert summary.empty


class TestProdSanityComesFromTheLabel:
    """"Test Automation PRD Run" no longer counts.  Changing the definition at
    the source rather than at each call site is what keeps the Coverage tab's
    Production Sanity view and the Backlog baseline on ONE definition."""

    @staticmethod
    def _reg():
        return SimpleNamespace(field=lambda lbl: None)

    def test_label_makes_it_prod_sanity(self, monkeypatch):
        monkeypatch.setattr(eng, "_get_labels", lambda c, pid: ["prod_sanity"])
        assert eng._get_prod_sanity({}, self._reg(), 1) is True

    def test_matched_case_insensitively(self, monkeypatch):
        monkeypatch.setattr(eng, "_get_labels", lambda c, pid: ["Prod_Sanity"])
        assert eng._get_prod_sanity({}, self._reg(), 1) is True

    def test_the_old_checkbox_no_longer_counts(self, monkeypatch):
        """A case with the field set but no label must NOT be prod sanity."""
        monkeypatch.setattr(eng, "_get_labels", lambda c, pid: ["big_regr_desktop"])
        assert eng._get_prod_sanity(
            {"custom_test_automation_prd_run": True}, self._reg(), 1) is False

    def test_one_spelling_shared_with_the_baseline(self):
        assert bl._LABEL_PROD_SANITY == br.PROD_SANITY_LABEL


class TestCoverageHeaderNamesItsFigure:
    """The column header must name the figure it leads with.  Production Sanity
    has no Partially category, so "excl. Partially" there would describe a
    distinction that is not on screen."""

    @staticmethod
    def _df(partial):
        return pd.DataFrame([{
            "BU": "ICI", "Scope": "Website", "Total": 100, "Automated": 80,
            "Backlog": 20 - partial, "Partially Automated": partial,
            "Coverage %": 80.0,
            "Coverage excl. Partially %": round(80 / (100 - partial) * 100, 1)}])

    def test_qualified_when_a_row_has_partial_gaps(self):
        assert "Coverage excl. Partially" in bl._summary_table_html(
            self._df(10), ["Total", "Automated"])

    def test_plain_when_none_has(self):
        html_ = bl._summary_table_html(self._df(0), ["Total", "Automated"])
        assert ">Coverage<" in html_ and "excl. Partially" not in html_


class TestBacklogHealthIsRegressionOnly:
    """The 3% health threshold was agreed for the regression baseline.  Borrowing
    it for Production Sanity would show a verdict nobody has agreed to."""

    @staticmethod
    def _df():
        return pd.DataFrame([{"BU": "ICI", "Scope": "Website", "Total": 100,
                              "Automated": 40, "Backlog": 60,
                              "Coverage %": 40.0}])

    def test_shown_by_default(self):
        """Still there after Backlog was folded into the stacked cell."""
        assert "bl-pct" in bl._summary_table_html(self._df(), ["Total", "Backlog"])

    def test_off_for_prod_sanity(self):
        html_ = bl._summary_table_html(self._df(), ["Total", "Backlog"],
                                       backlog_health=False)
        assert "bl-pct" not in html_ and ">60<" in html_


class TestLabelResolutionCost:
    """`_get_labels` runs once per CASE and used to reach through
    `@st.cache_data` every time — at ~24k cases the cache machinery, not the
    fetch, was the cost.  It showed up as a cold start that never painted."""

    def test_label_map_is_fetched_once_per_project(self, monkeypatch):
        calls = []
        eng._LABEL_MAP_MEMO.clear()
        monkeypatch.setattr(eng.tr, "fetch_labels",
                            lambda pid: calls.append(pid) or {1: "playwright"})
        for _ in range(500):
            eng._get_labels({"labels": [{"id": 1}]}, 7)
        assert calls == [7]

    def test_a_fresh_evaluation_re_reads_the_map(self, monkeypatch):
        """The memo must not outlive the cache entry it was built alongside."""
        eng._LABEL_MAP_MEMO[7] = {1: "stale"}
        monkeypatch.setattr(eng.tr, "fetch_labels", lambda pid: {1: "fresh"})
        eng._LABEL_MAP_MEMO.clear()          # what evaluate_rules() now does
        assert eng._get_labels({"labels": [{"id": 1}]}, 7) == ["fresh"]

    def test_prod_sanity_reuses_already_resolved_labels(self, monkeypatch):
        """Passing the list must not trigger a second resolution."""
        def _boom(*a, **k):
            raise AssertionError("resolved labels twice for one case")

        monkeypatch.setattr(eng, "_get_labels", _boom)
        assert eng._get_prod_sanity({}, None, labels=["prod_sanity"]) is True

    def test_no_label_means_no_pipeline(self):
        """An 11-BU expansion that can only produce empty frames is not worth
        running on every cold start."""
        raw = pd.DataFrame([{"labels": ["big_regr_desktop"]}])
        assert bl._carries_label(raw, "prod_sanity") is False
        assert bl._carries_label(
            pd.DataFrame([{"labels": ["prod_sanity"]}]), "prod_sanity") is True

class TestOutstandingStack:
    """Backlog · To be Updated · Partially answer one question — what is not
    covered by a working script — so they share one column.  Three headers wide
    enough to hold "PARTIALLY AUTOMATED" cost more width than the figures ever
    needed."""

    @staticmethod
    def _df():
        return pd.DataFrame([{
            "BU": "ICI", "Scope": "Website", "Total": 5713, "Automated": 4472,
            "Backlog": 237, "To be Updated": 376, "Partially Automated": 318,
            "Coverage %": 78.3}])

    _NUM = ["Total", "Automated", "Backlog", "Partially Automated",
            "To be Updated"]

    def test_one_header_replaces_three(self):
        html_ = bl._summary_table_html(self._df(), self._NUM)
        assert ">Outstanding<" in html_
        for gone in (">Backlog<", ">Partially Automated<", ">To be Updated<"):
            assert gone not in html_.split("<tbody>")[0], gone

    def test_all_three_figures_survive(self):
        html_ = bl._summary_table_html(self._df(), self._NUM)
        for n in ("237", "376", "318"):
            assert f"<b>{n}</b>" in html_, n

    def test_order_is_least_to_most_covered(self):
        html_ = bl._summary_table_html(self._df(), self._NUM)
        body = html_.split("<tbody>")[1]
        assert (body.index("BACKLOG".title()) < body.index("To be Updated")
                < body.index("Partially"))

    def test_the_health_verdict_keeps_its_place(self):
        """It used to hang off the Backlog column; folding that column in must
        not drop it."""
        assert "bl-pct" in bl._summary_table_html(self._df(), self._NUM)

    def test_header_and_body_cell_counts_agree(self):
        out = bl._summary_table_html(self._df(), self._NUM)
        head, body = out.split("<tbody>")
        n_th = len(re.findall(r"<th[ >]", head))
        for row in body.split("<tr")[1:]:
            assert row.count("<td") == n_th


class TestProdSanityAgreesAcrossTabs:
    """Production Sanity used to be case-based on the Coverage tab and row-based
    on the Backlog tab: one word, two numbers, two tabs.  Both now go through
    the same expansion and the same classification."""

    @staticmethod
    def _fixture(monkeypatch):
        rule = SimpleNamespace(
            bu="Drogas", scope="website", suite_id=1,
            countries_filter=["DRG LV", "DRG LT"],
            country_labels={"DRG LV": "LV", "DRG LT": "LT"},
            status_field_label="Automation Status",
            country_field_label="multi_countries")
        raw = pd.DataFrame([
            _case(case_id=1, labels=["big_regr_desktop", "prod_sanity"],
                  section_path="SD > Checkout", url="u1"),
            _case(case_id=2, labels=["big_regr_desktop"],
                  section_path="SD > Checkout", url="u2"),
            _case(case_id=3, labels=["prod_sanity"], device="Both",
                  section_path="SD > Content", url="u3"),
        ])
        auto = pd.DataFrame([{"case_id": 1, "country_label": "LV",
                              "device": "Desktop"}])
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, auto, [rule]))
        return raw, auto, [rule]

    def test_the_two_tabs_expand_the_same_rows(self, monkeypatch):
        raw, auto, rules = self._fixture(monkeypatch)
        backlog = bl._classify_expanded(
            bl._expand_baseline(raw, rules, member_label="prod_sanity"), auto)
        _nd, _ab, _ids, coverage = cov._baseline_like_backlog(
            raw, auto, rules, member_label="prod_sanity")
        assert len(backlog) == len(coverage)
        assert (sorted(backlog["case_id"].astype(int))
                == sorted(coverage["case_id"].astype(int)))

    def test_it_is_rows_not_cases(self, monkeypatch):
        """Case 3 carries only the prod_sanity label with Device=Both, so it
        contributes more rows than cases — which is the whole difference."""
        raw, auto, rules = self._fixture(monkeypatch)
        exp = bl._expand_baseline(raw, rules, member_label="prod_sanity")
        assert len(exp) > exp["case_id"].nunique()

    def test_the_regression_view_is_untouched(self, monkeypatch):
        raw, auto, rules = self._fixture(monkeypatch)
        _nd, _ab, _ids, regr = cov._baseline_like_backlog(raw, auto, rules)
        assert set(regr["case_id"].astype(int)) == {1, 2}


class TestOutstandingTracksAreFixed:
    """The verdict used to share the label's grid cell, so it widened that
    column on the Backlog line only — and with the block anchored right, any row
    with a wider figure or verdict slid sideways.  Three separate cells, so the
    markup a browser lays out is identical in shape on every row."""

    @staticmethod
    def _row(backlog, partial, tbu, total):
        return pd.DataFrame([{
            "BU": "X", "Scope": "Website", "Total": total, "Automated": 1,
            "Backlog": backlog, "Partially Automated": partial,
            "To be Updated": tbu, "Coverage %": 50.0}])

    _NUM = ["Total", "Backlog", "Partially Automated", "To be Updated"]

    def test_every_line_has_the_same_three_cells(self):
        html_ = bl._summary_table_html(self._row(19, 0, 21, 1260), self._NUM)
        cell = html_[html_.index('<span class="stack">'):html_.index("</span></td>")]
        assert cell.count("<u>") == 3 and cell.count("<i>") == 3
        assert cell.count("<b>") == 3

    def test_the_verdict_never_shares_the_label_cell(self):
        html_ = bl._summary_table_html(self._row(19, 0, 21, 1260), self._NUM)
        assert "bl-pct" in html_
        # the verdict closes before the label opens
        assert "</u><i>" in html_

    def test_shape_is_identical_with_a_four_figure_number(self):
        """Marionnaud's 1,419 must not reshape the block.  Compares the TAG
        sequence only: the verdict's colour and tooltip legitimately differ
        between a healthy backlog and an unhealthy one."""
        def _tags(df):
            h = bl._summary_table_html(df, self._NUM)
            cell = h[h.index('class="stack"'):h.index("</span></td>")]
            return re.findall(r"</?([a-z]+)", cell)

        assert (_tags(self._row(19, 0, 21, 1260))
                == _tags(self._row(240, 1419, 130, 5778)))


class TestLabelMemoSurvivesCacheHits:
    """`evaluate_rules` is the single-flight WRAPPER — it runs on every call,
    hits included.  Clearing the memo there wiped it on every render and sent
    `_get_labels` back through `@st.cache_data` once per case, which is the cost
    the memo exists to remove."""

    def test_the_wrapper_does_not_clear_the_memo(self, monkeypatch):
        eng._LABEL_MAP_MEMO.clear()
        eng._LABEL_MAP_MEMO[7] = {1: "playwright"}
        monkeypatch.setattr(eng, "_evaluate_rules_cached", lambda names: "ok")
        eng.evaluate_rules(("KV JAVA",))
        assert eng._LABEL_MAP_MEMO == {7: {1: "playwright"}}

    def test_a_real_recomputation_does_clear_it(self, monkeypatch):
        """The memo must not outlive the cache entry it was built alongside."""
        import inspect
        src = inspect.getsource(eng._evaluate_rules_cached)
        assert "_LABEL_MAP_MEMO.clear()" in src


class TestFilterRecipe:
    """The download carries a second sheet saying how to pull the same subset
    out of TestRail.  It is generated from the rules, so it cannot drift from
    the numbers it explains — and it names what TestRail cannot express, which
    is what a mismatch actually needs explaining."""

    def test_names_the_field_this_bu_is_decided_by(self):
        r = bl._filter_recipe("Kruidvat", "website", "backlog", 90, 54)
        fields = " ".join(r["Field"])
        assert "Automation Status KV SPR" in fields
        assert "Automation Status Testim Desktop" in fields

    def test_the_playwright_rule_carries_its_label_gate(self):
        """Filtering on the status alone would pull in every legacy case that
        shares the generic field."""
        r = bl._filter_recipe("Kruidvat", "website", "automated", 10, 5)
        row = r[r["Field"].str.contains("playwright")].iloc[0]
        assert "AND label: playwright" in row["Filter"]

    def test_the_predicate_matches_the_category(self):
        auto = bl._filter_recipe("Drogas", "website", "automated", 1, 1)
        na   = bl._filter_recipe("Drogas", "website", "not_applicable", 1, 1)
        assert "one of: Automated" in " ".join(auto["Filter"])
        assert "Automation not applicable" in " ".join(na["Filter"])

    def test_it_states_what_testrail_cannot_do(self):
        for cat, needle in (("backlog", "automated NOWHERE"),
                            ("partially_automated", "No TestRail filter"),
                            ("automated", "wins over Automated")):
            r = bl._filter_recipe("ICI Paris XL", "website", cat, 1, 1)
            assert needle in " ".join(r["Filter"]), cat

    def test_it_states_both_counts(self):
        r = bl._filter_recipe("Drogas", "website", "backlog", 90, 54)
        assert "90 rows over 54 cases" in " ".join(r["Filter"])

    def test_the_conditional_country_is_called_out(self):
        r = bl._filter_recipe("ICI Paris XL", "website", "total", 1, 1)
        assert "Highest" in " ".join(r["Filter"])

    def test_prod_sanity_names_its_own_label(self):
        """Until 2026-10-20 the tiles never passed the run, so a Production
        Sanity file told the reader to filter on the big_regr labels."""
        r = bl._filter_recipe("Drogas", "website", "total", 1, 1, run=bl.RUN_PS)
        text = " ".join(r["Filter"])
        assert "contains prod_sanity" in text
        assert "big_regr" not in text

    def test_each_run_describes_its_own_cases_and_devices(self):
        def text(run, scope="website"):
            return " ".join(bl._filter_recipe("Drogas", scope, "total", 1, 1,
                                              run=run)["Filter"])
        assert "big_regr_desktop" in text(bl.RUN_BIG)
        assert "from the labels" in text(bl.RUN_BIG)
        assert "Device field" in text(bl.RUN_PS)
        assert "Both = 2 rows" in text(bl.RUN_PS)
        assert "contains ext_prod_sanity" in text(bl.RUN_EXT)
        assert "Device field" in text(bl.RUN_EXT)
        assert "Highest" in text(bl.RUN_SMOKE)
        assert "big_regr_desktop" in text(bl.RUN_SMOKE)
        small = bl._filter_recipe("Drogas", "website", "total", 1, 1,
                                  run=bl.RUN_SMALL)
        assert "Smaller NR" in " ".join(small["Field"])

    def test_the_mobile_app_recipe_is_priority_based(self):
        r = " ".join(bl._filter_recipe("Drogas", "mobile_app", "total", 1, 1)["Filter"])
        assert "big_regr" not in r
        assert "High or Highest" in r

    def test_a_framework_recipe_lists_only_what_feeds_that_tile(self):
        # The regression run: Drogas' sanity runs read no Testim rule at all.
        def fields(fw):
            return " ".join(bl._filter_recipe("Drogas", "website", "automated",
                                              1, 1, framework=fw)["Field"])

        def filters(fw):
            return " ".join(bl._filter_recipe("Drogas", "website", "automated",
                                              1, 1, framework=fw)["Filter"])
        assert "Testim Desktop" in fields("TestIM")
        assert "(java)" not in fields("TestIM")
        assert "(java)" in fields("Java")
        assert "Testim" not in fields("Java")
        assert "does NOT contain playwright" in filters("Java")
        assert "contains playwright" in filters("Playwright")
        # The rule that put the lead's 14 rows under TestIM, not Java.
        assert "newest" in filters("TestIM")


class TestFrameworkTilesDownloadTheirRows:
    """The framework tiles download their rows like the six tiles above them,
    and the file is filtered by the same function that counted the tile
    (Matteo, 2026-10-20: why is this part not clickable?)."""

    @staticmethod
    def _frames():
        exp = pd.DataFrame({
            "case_id":       [1, 1, 2, 2, 3, 4],
            "country_label": ["LV", "LT", "LV", "LV", "LV", "LV"],
            "device":        ["Desktop", "Desktop", "Desktop", "Mobile",
                              "Desktop", "Desktop"],
            "category":      ["automated"] * 5 + ["backlog"],
        })
        # Case 2 Desktop appears twice: after the precedence every rule that
        # matched keeps its row, all relabelled to the winner.
        auto = pd.DataFrame({
            "case_id":       [1, 1, 2, 2, 2, 3, 4],
            "country_label": ["LV", "LT", "LV", "LV", "LV", "LV", "LV"],
            "device":        ["Desktop", "Desktop", "Desktop", "Desktop",
                              "Mobile", "Desktop", "Desktop"],
            "framework":     ["java", "java", "testim_desktop", "testim_desktop",
                              "java", "playwright", "java"],
        })
        return exp, auto

    @staticmethod
    def _evidence(monkeypatch, exp, auto):
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (
            pd.DataFrame({"case_id": [1, 2, 3, 4]}), None, []))
        return bl._evidence_frame(exp, "website", auto=auto)

    def test_only_automated_rows_get_a_framework(self):
        exp, auto = self._frames()
        assert list(bl._row_frameworks(exp, auto)) == [
            "Java", "Java", "TestIM", "Java", "Playwright", ""]

    def test_the_newest_wins_if_two_ever_meet(self):
        exp, auto = self._frames()
        both = pd.concat([auto, auto.iloc[[0]].assign(framework="testim_desktop")])
        assert bl._row_frameworks(exp, both).iloc[0] == "TestIM"

    def test_no_automated_rows_no_framework(self):
        exp, _auto = self._frames()
        assert set(bl._row_frameworks(exp, None)) == {""}

    def test_each_tile_s_file_holds_exactly_its_tile_s_rows(self, monkeypatch):
        exp, auto = self._frames()
        s = bl._stats(exp, auto)
        ev = self._evidence(monkeypatch, exp, auto)
        assert (s["java"], s["testim"], s["playwright"]) == (3, 1, 1)
        for key, name in bl._FRAMEWORK_TILES:
            rows = bl._rows_for_framework(ev, name)
            assert len(rows) == s[key], name
            assert rows["Case ID"].nunique() == s[f"u_{key}"], name
            assert "_cat" not in rows.columns

    def test_the_download_filters_on_the_framework(self, monkeypatch):
        import io as _io
        exp, auto = self._frames()
        ev = self._evidence(monkeypatch, exp, auto)
        payload = bl._csv_writer(ev, "automated", framework="TestIM")()
        assert pd.read_csv(_io.BytesIO(payload))["Case ID"].tolist() == ["C2"]

    def test_every_tile_file_names_the_framework_of_its_rows(self, monkeypatch):
        exp, auto = self._frames()
        assert "Framework" in self._evidence(monkeypatch, exp, auto).columns
        # Without automated rows the column would be empty on every row.
        assert "Framework" not in bl._evidence_frame(exp, "website").columns

    def test_the_detail_view_wires_one_download_per_framework_tile(self):
        import inspect
        src = inspect.getsource(bl._detail_view)
        assert 'key=f"tile_{key_base}_fw_' in src     # the stretched-button CSS
        assert "framework=name" in src
        assert "run=run" in src

    def test_the_file_name_carries_the_run(self):
        assert bl._tile_file_name("Superdrug / Savers", bl.RUN_PS, "TestIM") == (
            "Superdrug_Savers_Production_Sanity_TestIM.xlsx")


class TestSanityTestimCountsOnlyOnWatsonsTurkey:
    """Production sanity runs in Testim on Watsons Turkey only; elsewhere a
    Testim script is a regression script and the sanity case is still to be
    automated for production (Matteo's lead, 2026-10-20).  Drogas' Production
    Sanity went from 328 to 272 automated rows: her number."""

    DRG = tuple(r for r in bl.ALL_RULES if r.bu == "Drogas" and r.scope == "website")
    WTR = tuple(r for r in bl.ALL_RULES
                if r.bu == "Watsons Turkey" and r.scope == "website")

    def _name(self, framework):
        return next(r.name for r in self.DRG if r.framework == framework)

    def _raw(self, pw=False):
        labels = ["big_regr_desktop", "prod_sanity"] + (["playwright"] if pw else [])
        common = dict(suite_id=16093, deprecated=False, device="Desktop",
                      multi_countries=["LV"], testim_country_coverage=["LV"],
                      **{"status_Automation Status Testim Desktop": "Automated UAT"})
        return pd.DataFrame([
            _case(case_id=1, labels=labels, **common,
                  **{"status_Automation Status": "Automated"}),
            _case(case_id=2, labels=labels[:2], **common,
                  **{"status_Automation Status": "Ready to be automated"}),
            _case(case_id=3, labels=labels[:2], **common,
                  **{"status_Automation Status": "Automation not applicable"}),
        ])

    def _auto(self):
        """As the rules engine leaves them: case 1 is covered by Testim AND
        the generic field, and the precedence relabelled both rows TestIM.
        The Testim row comes first, as a deduplication would find it."""
        td, java = self._name("testim_desktop"), self._name("java")
        rows = [(1, td), (1, java), (2, td), (3, td)]
        return pd.DataFrame([{"bu": "Drogas", "case_id": c, "country_label": "LV",
                              "device": "Desktop", "framework": "testim_desktop",
                              "rule_name": n} for c, n in rows])

    def test_the_testim_pair_is_dropped_outside_watsons_turkey(self):
        assert {r.framework for r in bl._sanity_rules(self.DRG, "Drogas")} == {"java"}
        assert bl._sanity_rules(list(self.WTR), "Watsons Turkey") == list(self.WTR)

    def test_a_row_testim_and_the_generic_field_cover_becomes_java(self):
        out = bl._sanity_automated(self._auto(), self._raw(), self.DRG, "Drogas")
        assert set(out["case_id"]) == {1}
        assert set(out["framework"]) == {"java"}

    def test_the_playwright_label_still_wins(self):
        out = bl._sanity_automated(self._auto(), self._raw(pw=True), self.DRG, "Drogas")
        assert set(out["framework"]) == {"playwright"}

    def test_testim_only_rows_follow_the_generic_field(self):
        raw, auto = self._raw(), self._auto()
        exp = bl._classify_expanded(
            bl._expand_baseline(raw, bl._sanity_rules(self.DRG, "Drogas"),
                                member_label="prod_sanity"),
            bl._sanity_automated(auto, raw, self.DRG, "Drogas"))
        assert dict(zip(exp["case_id"].astype(int), exp["category"])) == {
            1: "automated", 2: "backlog", 3: "not_applicable"}

    def test_the_regression_baseline_still_counts_testim(self):
        raw, auto = self._raw(), self._auto()
        exp = bl._classify_expanded(bl._expand_baseline(raw, self.DRG), auto)
        assert set(exp["category"]) == {"automated"}

    def test_watsons_turkey_keeps_its_testim_rows(self):
        auto = self._auto().assign(bu="Watsons Turkey")
        assert bl._sanity_automated(auto, self._raw(), self.WTR,
                                    "Watsons Turkey") is auto

    def test_coverage_filters_before_it_deduplicates(self, monkeypatch):
        """One row per (case, country, device) no longer says which rules
        covered it: deduplicating first would keep case 1's Testim row and
        then drop the case, although the generic field automates it."""
        monkeypatch.setattr(cov, "_load_scope", lambda scope: (
            self._raw(), self._auto(), list(self.DRG)))
        _status, _nd, auto = cov._bu_frames.__wrapped__("website", "Drogas",
                                                        sanity=True)
        assert list(zip(auto["case_id"], auto["framework"])) == [(1, "java")]

    def test_the_recipe_lists_the_rules_the_run_reads(self):
        def fields(bu, run):
            return " ".join(bl._filter_recipe(bu, "website", "total", 1, 1,
                                              run=run)["Field"])
        assert "Testim" not in fields("Drogas", bl.RUN_PS)
        assert "Testim" not in fields("Drogas", bl.RUN_EXT)
        assert "Testim" in fields("Drogas", bl.RUN_BIG)
        assert "Testim" in fields("Watsons Turkey", bl.RUN_PS)


class TestOneBuCannotDecideAnother:
    """TestRail custom fields are global, so a Perfume Shop case can carry a
    value in `Automation Status SD`.  Scanning every `status_*` column let
    Superdrug's field classify a TPS row — and the export honestly named it,
    which is how the QA lead found it."""

    @staticmethod
    def _rule(bu="The Perfume Shop", field="Automation Status"):
        return SimpleNamespace(
            bu=bu, scope="website", suite_id=1,
            status_field_label=field,
            countries_filter=["TPS GB"], country_labels={"TPS GB": "GB"},
            country_field_label="multi_countries")

    @staticmethod
    def _raw(**status):
        return pd.DataFrame([{
            "case_id": 1, "labels": ["big_regr_desktop"],
            "multi_countries": ["TPS GB"], "device": "Desktop",
            "type_label": "Regression", "priority_label": "High",
            "title": "t", "url": "u", "section_path": "TPS > X", **status}])

    def test_another_bus_field_no_longer_classifies(self):
        exp = bl._expand_baseline(
            self._raw(**{"status_Automation Status": None,
                         "status_Automation Status SD": "Automation not applicable"}),
            [self._rule()])
        assert exp.iloc[0]["_cat_base"] == "unknown"

    def test_the_bus_own_field_still_does(self):
        exp = bl._expand_baseline(
            self._raw(**{"status_Automation Status": "Automation not applicable"}),
            [self._rule()])
        assert exp.iloc[0]["_cat_base"] == "not_applicable"

    def test_the_device_path_cannot_smuggle_one_back(self):
        """The per-device TestIM re-classification must respect the same list."""
        exp = bl._expand_baseline(
            self._raw(**{"status_Automation Status": "Not automated",
                         "status_Automation Status Testim Desktop":
                             "Automation not applicable"}),
            [self._rule()])          # this rule does NOT read the Testim field
        assert exp.iloc[0]["_cat_base"] == "backlog"

    def test_the_export_cannot_name_a_field_that_did_not_decide(self):
        case = {"status_Automation Status": None,
                "status_Automation Status SD": "Automation not applicable"}
        allowed = ["status_Automation Status"]
        assert bl._deciding_field(case, "Desktop", "not_applicable", allowed)[0] == "—"
        # unrestricted, it still reports whatever it finds — the old behaviour
        assert bl._deciding_field(case, "Desktop", "not_applicable")[0] \
            == "Automation Status SD"


class TestSmallNrIsASubset:
    """Small NR marks a SUBSET of the big_regr baseline, not a baseline of its
    own: every case carrying it is already counted, so the filter can only
    narrow the rows — never add one."""

    @staticmethod
    def _expanded():
        return pd.DataFrame([
            {"case_id": 1, "country_label": "NL", "device": "Desktop",
             "category": "automated"},
            {"case_id": 2, "country_label": "NL", "device": "Desktop",
             "category": "backlog"},
            {"case_id": 3, "country_label": "NL", "device": "Desktop",
             "category": "automated"},
        ])

    def test_the_subset_never_grows_the_baseline(self, monkeypatch):
        exp = self._expanded()
        raw = pd.DataFrame([{"case_id": i, "small_nr": i in (1, 2)}
                            for i in (1, 2, 3)])
        monkeypatch.setattr(bl, "_load_scope",
                            lambda scope: (raw, pd.DataFrame(), []))
        monkeypatch.setattr(bl, "_backlog_data",
                            lambda: (pd.DataFrame([{"BU": "Drogas",
                                                    "Scope": "Website"}]),
                                     {("Drogas", "website"): exp}, {}))
        _summary, small, _auto = bl._run_data(bl.RUN_SMALL, "website")
        rows = small[("Drogas", "website")]
        assert len(rows) == 2 and set(rows["case_id"]) == {1, 2}
        assert len(rows) <= len(exp)

    def test_no_checkbox_means_an_empty_run(self, monkeypatch):
        monkeypatch.setattr(bl, "_load_scope",
                            lambda scope: (pd.DataFrame(), pd.DataFrame(), []))
        monkeypatch.setattr(bl, "_backlog_data",
                            lambda: (pd.DataFrame(), {}, {}))
        summary, _e, _a = bl._run_data(bl.RUN_SMALL, "website")
        assert summary.empty

    def test_the_big_run_is_the_untouched_payload(self, monkeypatch):
        payload = (pd.DataFrame([{"BU": "X"}]), {"k": "v"}, {"k": "w"})
        monkeypatch.setattr(bl, "_backlog_data", lambda: payload)
        assert bl._run_data(bl.RUN_BIG, "website") == payload


class TestRunsShareNoWidgetState:
    """Each run drives the same tiles and the same pivot, so their widget keys
    must differ: sharing one would let a Country/Device choice made on the big
    baseline reappear on Production Sanity, over different rows."""

    def test_the_pivot_key_carries_the_run(self):
        import inspect
        src = inspect.getsource(bl._detail_view)
        assert "run_key" in src and "_baseline_pivot" in src
        assert "{run_key}" in src

    def test_the_tile_keys_carry_the_run(self):
        import inspect
        src = inspect.getsource(bl._detail_view)
        head = src[:src.index("_baseline_pivot")]
        assert "RUNS.index(run)" in head

    def test_each_run_s_tiles_export_that_run_s_rows(self, monkeypatch):
        # Until 2026-10-01 every run downloaded the regression rows.
        frames = {run: {("Drogas", "website"): pd.DataFrame({"case_id": [i]})}
                  for i, run in enumerate(bl.RUNS)}
        monkeypatch.setattr(bl, "_run_data", lambda run, scope: (None, frames[run], {}))
        monkeypatch.setattr(bl, "_evidence_frame",
                            lambda exp, scope, bu, **kw: exp)
        for i, run in enumerate(bl.RUNS):
            out = bl._build_tile_evidence.__wrapped__("Drogas", "website", run)
            assert out["case_id"].tolist() == [i], run


class TestSmallNrFieldResolution:
    """The checkbox is known by its LABEL in the TestRail UI and by a system
    name in the API.  Narrowing the lookup to one of them emptied the whole run
    without an error — the column simply never appeared."""

    @staticmethod
    def _reg(known):
        return SimpleNamespace(field=lambda n: (
            SimpleNamespace(system_name="custom_x") if n == known else None))

    @pytest.mark.parametrize("known", ["Smaller NR", "small_nr",
                                       "custom_small_nr", "custom_smaller_nr"])
    def test_resolves_under_any_of_its_names(self, known):
        assert eng._get_small_nr({"custom_x": True}, self._reg(known)) is True

    def test_unticked_is_false_not_missing(self):
        assert eng._get_small_nr({"custom_x": False},
                                 self._reg("small_nr")) is False

    def test_an_unknown_field_does_not_raise(self):
        assert eng._get_small_nr({}, self._reg("something else")) is False


class TestRunMeanings:
    """Switching run changes every number on the page, so each one carries the
    sentence that says what it is — the explanation that had nowhere to live
    once the tile tooltips went."""

    def test_every_run_has_one(self):
        assert set(bl._RUN_MEANING) == set(bl.RUNS)
        assert all(v.strip() for v in bl._RUN_MEANING.values())

    def test_each_names_the_field_it_is_defined_by(self):
        assert "big_regr" in bl._RUN_MEANING[bl.RUN_BIG]
        assert "small_nr" in bl._RUN_MEANING[bl.RUN_SMALL]
        assert "prod_sanity" in bl._RUN_MEANING[bl.RUN_PS]

    def test_the_subset_is_described_as_one(self):
        """Small NR narrows the baseline; calling it anything else would invite
        adding its total to the big one."""
        assert "subset" in bl._RUN_MEANING[bl.RUN_SMALL].lower()

    def test_prod_sanity_says_it_is_separate(self):
        assert "separately" in bl._RUN_MEANING[bl.RUN_PS]


class TestCountryColumnBelongsToItsBu:
    """Country fields carry the tokens of every BU sharing the suite, so an ICI
    row listed "IPXL NL, MRN, MFR" and read as if it counted for Marionnaud.
    The counts never did — a case with no token of this BU is dropped before
    expansion — but a column saying otherwise is worse than no column."""

    @staticmethod
    def _rule():
        return SimpleNamespace(
            bu="ICI Paris XL", scope="website", suite_id=1, framework="java",
            status_field_label="Automation Status", automated_values=["Automated"],
            countries_filter=["IPXL NL", "IPXL BE"],
            country_labels={"IPXL NL": "NL", "IPXL BE": "BE"},
            country_field_label="multi_countries", labels_filter=[],
            type_filter=[])

    @staticmethod
    def _raw(countries):
        return pd.DataFrame([{
            "case_id": 1, "title": "t", "url": "u", "section_path": "ICI > X",
            "labels": ["big_regr_desktop"], "multi_countries": countries,
            "device": "Desktop", "type_label": "Regression",
            "priority_label": "High",
            "status_Automation Status": "Not automated"}])

    def _evidence(self, monkeypatch, countries):
        rule = self._rule()
        raw = self._raw(countries)
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, pd.DataFrame(), [rule]))
        monkeypatch.setattr(bl, "ALL_RULES", [rule])
        exp = bl._classify_expanded(bl._expand_baseline(raw, [rule]), pd.DataFrame())
        return bl._evidence_frame(exp, "website", "ICI Paris XL")

    def test_only_this_bus_tokens_are_shown_as_counted(self, monkeypatch):
        ev = self._evidence(monkeypatch, ["IPXL NL", "MRN", "MFR"])
        assert ev.iloc[0]["Countries counted for this BU"] == "IPXL NL"

    def test_the_others_are_kept_but_named_as_others(self, monkeypatch):
        """Still visible — they explain the TestRail field — but never mistaken
        for something this BU is counted on."""
        ev = self._evidence(monkeypatch, ["IPXL NL", "MRN", "MFR"])
        assert ev.iloc[0]["Other BUs on this case"] == "MRN, MFR"

    def test_no_extra_column_when_the_case_is_this_bus_only(self, monkeypatch):
        ev = self._evidence(monkeypatch, ["IPXL NL", "IPXL BE"])
        assert "Other BUs on this case" not in ev.columns

    def _with_tool_fields(self, monkeypatch, **cols):
        rule = self._rule()
        raw = self._raw(["IPXL NL", "IPXL BE"])
        for c, v in cols.items():
            raw[c] = [v]
        monkeypatch.setattr(bl, "_load_scope",
                            lambda scope: (raw, pd.DataFrame(), [rule]))
        monkeypatch.setattr(bl, "ALL_RULES", [rule])
        exp = bl._classify_expanded(bl._expand_baseline(raw, [rule]),
                                    pd.DataFrame())
        return bl._evidence_frame(exp, "website", "ICI Paris XL")

    def test_the_field_that_decides_a_testim_row_is_in_the_export(
            self, monkeypatch):
        """A TestIM row is attributed by "Testim Country Coverage", NOT by
        multi_countries — and that field used to be missing from the export.
        Sixty-six ICI cases read "Automated UAT" beside a Backlog verdict with
        nothing in the file to explain the gap."""
        ev = self._with_tool_fields(monkeypatch,
                                    testim_country_coverage=["IPXL LU"])
        assert "Testim Country Coverage" in ev.columns
        assert set(ev["Testim Country Coverage"]) == {"IPXL LU"}

    def test_it_is_shown_raw_and_named_as_TestRail_names_it(self, monkeypatch):
        """Unlike "Countries counted for this BU" it makes no claim about
        counting, so it is not filtered: it is the field, and it has to match
        TestRail character for character to be reconcilable by hand."""
        ev = self._with_tool_fields(
            monkeypatch, testim_country_coverage=["IPXL LU", "MRN"])
        assert set(ev["Testim Country Coverage"]) == {"IPXL LU, MRN"}

    def test_a_tool_this_bu_never_uses_gets_no_column(self, monkeypatch):
        """An always-empty column claims a check that was never made."""
        ev = self._with_tool_fields(monkeypatch,
                                    testim_country_coverage=["IPXL NL"],
                                    playwright_country_coverage=[])
        assert "Testim Country Coverage" in ev.columns
        assert "Playwright Country Coverage" not in ev.columns

    def _lu_evidence(self, monkeypatch, priority):
        """ICI's real rule, LU included — the conditional token lives there."""
        rule = self._rule()
        rule.countries_filter = ["IPXL NL", "IPXL BE", "IPXL LU"]
        rule.country_labels = {"IPXL NL": "NL", "IPXL BE": "BE",
                               "IPXL LU": "LU"}
        raw = self._raw(["IPXL NL", "IPXL BE", "IPXL LU"])
        raw.loc[0, "priority_label"] = priority
        monkeypatch.setattr(bl, "_load_scope",
                            lambda scope: (raw, pd.DataFrame(), [rule]))
        monkeypatch.setattr(bl, "ALL_RULES", [rule])
        exp = bl._classify_expanded(bl._expand_baseline(raw, [rule]),
                                    pd.DataFrame())
        return exp, bl._evidence_frame(exp, "website", "ICI Paris XL")

    def test_a_conditional_token_that_counts_nowhere_is_not_listed_as_counted(
            self, monkeypatch):
        """ICI's LU counts only on Highest, so on a High case it produces no
        row at all.  The column said "IPXL NL, IPXL BE, IPXL LU" next to two
        exported rows — three countries named, two delivered, and no way to see
        which one went missing."""
        exp, ev = self._lu_evidence(monkeypatch, "High")
        assert sorted(exp["country_label"]) == ["BE", "NL"]      # LU: no row
        assert set(ev["Countries counted for this BU"]) == {"IPXL NL, IPXL BE"}

    def test_the_same_token_IS_listed_when_it_does_count(self, monkeypatch):
        """The column must not simply hide LU — on a Highest case it counts,
        and hiding it there would be the same lie in the other direction."""
        exp, ev = self._lu_evidence(monkeypatch, "Highest")
        assert sorted(exp["country_label"]) == ["BE", "LU", "NL"]
        assert set(ev["Countries counted for this BU"]) == {
            "IPXL NL, IPXL BE, IPXL LU"}

    def test_the_column_always_matches_the_rows_beside_it(self, monkeypatch):
        """The invariant behind both tests above: whatever the column names,
        that is exactly the set of countries the export delivered rows for."""
        for priority in ("High", "Highest"):
            exp, ev = self._lu_evidence(monkeypatch, priority)
            listed = {t.strip() for t in
                      ev.iloc[0]["Countries counted for this BU"].split(",")}
            iso = {"IPXL NL": "NL", "IPXL BE": "BE", "IPXL LU": "LU"}
            assert {iso[t] for t in listed} == set(exp["country_label"]), priority

    def test_a_case_with_no_token_of_this_bu_produces_no_rows(self, monkeypatch):
        """The counting guarantee behind all of the above."""
        rule = self._rule()
        assert bl._expand_baseline(self._raw(["MRN"]), [rule]).empty


class TestRateLimitPolicy:
    """The cap MOVES — the 429 body has said 180, then 50 (2026-08-14), then 5
    (2026-08-17), then 20 (2026-09-26) requests/minute — and each time we
    paced for an old number the dashboard either stopped loading or crawled.
    So the number is no longer ours to maintain: it is learned from the
    limiter, downwards from every 429 and upwards by one probe per download.

    A 429 must also be waited out rather than given up on: TestRail asks for
    41-57s when the window is full, and the old 30s cap failed the load before
    it reopened."""

    def test_the_pacer_stays_under_the_cap(self):
        """The invariant: the pace never exceeds the allowance, whatever that
        allowance currently is."""
        from src import testrail_client as trc
        trc._repace()
        assert 60 / trc._S.pace_interval <= trc._effective_limit()

    def test_the_ceiling_is_testrails_historical_level(self):
        """The pacer may learn upwards now, so what bounds it is a CEILING —
        the 180/min TestRail enforced before August 2026 and said it would
        restore — not a pessimistic default it can never leave."""
        from src import testrail_client as trc
        assert trc._CEILING_DEFAULT == 180
        assert trc._SEED_LIMIT < trc._CEILING_DEFAULT

    def test_a_download_probes_twice_the_last_known_cap(self, monkeypatch):
        """TestRail sends no rate-limit header on a success, so a raised cap
        is only discovered by asking for more.  2026-09-26: the cap was 20
        while the dashboard still paced for 5."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_declared", 180)
        monkeypatch.setattr(trc._S, "limit_observed", 20)     # TestRail said 20
        monkeypatch.setattr(trc._S, "probe_target", 40)
        trc._start_probe_window()
        assert trc._effective_limit() == 40                  # 2 × 20
        assert trc._S.limit_observed is None                   # listening again

    def test_an_unrefused_probe_doubles_again_next_time(self, monkeypatch):
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_declared", 180)
        monkeypatch.setattr(trc._S, "limit_observed", None)    # nobody refused 40
        monkeypatch.setattr(trc._S, "probe_target", 40)
        trc._start_probe_window()
        assert trc._effective_limit() == 80

    def test_the_probe_never_passes_the_ceiling(self, monkeypatch):
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_declared", 180)
        monkeypatch.setattr(trc._S, "limit_observed", None)
        monkeypatch.setattr(trc._S, "probe_target", 160)
        trc._start_probe_window()
        assert trc._effective_limit() == 180
        trc._start_probe_window()
        assert trc._effective_limit() == 180

    def test_a_refused_probe_paces_at_exactly_what_testrail_said(self, monkeypatch):
        """Overshooting costs one refusal, and the refusal names the answer."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_declared", 180)
        monkeypatch.setattr(trc._S, "limit_observed", None)
        monkeypatch.setattr(trc._S, "probe_target", 40)
        trc._learn_limit('{"error":"API Rate Limit Exceeded - 20 per minute '
                         'maximum allowed. Retry after 34 seconds."}')
        assert trc._effective_limit() == 20
        assert trc._S.limit_observed == 20

    def test_an_unreadable_429_halves_the_pace_instead_of_repeating_it(
            self, monkeypatch):
        """If TestRail ever changes the wording, a 429 must still slow us
        down — otherwise the probe would ask for the refused rate forever."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_declared", 180)
        monkeypatch.setattr(trc._S, "limit_observed", None)
        monkeypatch.setattr(trc._S, "probe_target", 80)
        trc._learn_limit("Too Many Requests")
        assert trc._effective_limit() == 40
        trc._learn_limit("Too Many Requests")
        assert trc._effective_limit() == 20

    def test_a_ceiling_from_the_secrets_is_respected(self, monkeypatch):
        """TESTRAIL_RATE_LIMIT is a ceiling now: learning can never exceed it."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_declared", 30)
        monkeypatch.setattr(trc._S, "limit_observed", None)
        monkeypatch.setattr(trc._S, "probe_target", 20)
        trc._start_probe_window()
        assert trc._effective_limit() == 30

    def test_every_download_opens_a_probe_window(self, monkeypatch):
        """The probe rides on the download — the one moment enough requests go
        out to exceed the old cap — and nowhere else."""
        from src import testrail_client as trc
        calls = []
        monkeypatch.setattr(trc, "_start_probe_window", lambda: calls.append(1))
        monkeypatch.setattr(trc, "_WARMED_AT", 0.0)
        monkeypatch.setattr(trc, "_warm_failures", 0)
        monkeypatch.setattr(trc, "resolve_project_id", lambda sid: 1)
        monkeypatch.setattr(trc, "fetch_cases", lambda p, s: [])
        monkeypatch.setattr(trc, "fetch_sections", lambda p, s: [])
        monkeypatch.setattr(trc, "fetch_labels", lambda p: {})
        trc.prefetch_all_suites([1])
        trc.prefetch_all_suites([1])           # inside the interval: no download
        assert calls == [1]

    def test_a_small_cap_keeps_a_whole_request_in_reserve(self):
        """15% of 5 is three quarters of a request — less slack than the single
        unpaced pool probe spends, which is how the 2026-09-11 cold start 429'd
        on every request for seventeen minutes.  Below ~7/min the reserve has
        to be a whole request, not a percentage."""
        from src import testrail_client as trc
        assert trc._paced_per_account(5) <= 4.0
        assert trc._paced_per_account(5) * 4 <= 5 * 4 - 4   # 4 accounts, 4 spare

    def test_a_large_cap_is_left_exactly_as_it_was(self):
        """The reserve must not become a tax once the cap is restored — at
        180/min the old percentage is still the binding constraint."""
        from src import testrail_client as trc
        assert trc._paced_per_account(180) == pytest.approx(180 * trc._HEADROOM)
        assert trc._paced_per_account(50) == pytest.approx(50 * trc._HEADROOM)

    def test_the_paced_rate_is_always_positive_and_under_the_cap(self):
        """Including the degenerate caps: 1/min must still pace something, and
        nothing may ever pace AT the cap."""
        from src import testrail_client as trc
        for cap in (1, 2, 3, 5, 7, 10, 50, 180, 1000):
            paced = trc._paced_per_account(cap)
            assert 0 < paced < cap, cap

    def test_the_cap_is_read_out_of_the_429_body(self, monkeypatch):
        """TestRail states the real number in the error it sends back."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_observed", None)
        monkeypatch.setattr(trc._S, "limit_declared", 50)
        trc._learn_limit('{"error":"API Rate Limit Exceeded - 5 per minute '
                         'maximum allowed. Retry after 57 seconds."}')
        assert trc._effective_limit() == 5

    def test_the_cap_is_never_raised_by_a_429(self, monkeypatch):
        """A stray higher figure must not undo what we already learned — the
        expensive mistake is always the optimistic one."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "limit_observed", 5)
        monkeypatch.setattr(trc._S, "limit_declared", 50)
        trc._learn_limit("API Rate Limit Exceeded - 200 per minute maximum allowed.")
        assert trc._effective_limit() == 5

    def test_a_slot_reserved_before_a_cooldown_is_not_used(self, monkeypatch):
        """Pushing the pacer back only moved slots handed out afterwards: a
        thread already asleep on an earlier slot still fired into the window
        TestRail had just closed — 16 refusals from 16 threads in a simulated
        cold download.  It must take a fresh slot after the cooldown instead."""
        from src import testrail_client as trc
        sleeps: list[float] = []

        def _sleep(s):
            sleeps.append(s)
            if len(sleeps) == 1:
                trc._pace_cooldown(30)      # another thread got a 429 meanwhile

        monkeypatch.setattr(trc.time, "sleep", _sleep)
        monkeypatch.setattr(trc._S, "pace_interval", 1.0)
        monkeypatch.setattr(trc._S, "pace_next", trc.time.time() + 1.0)
        monkeypatch.setattr(trc._S, "pace_epoch", 0)
        trc._pace()
        assert len(sleeps) == 2 and sleeps[1] >= 28

    def test_without_a_cooldown_a_slot_is_used_as_reserved(self, monkeypatch):
        from src import testrail_client as trc
        sleeps: list[float] = []
        monkeypatch.setattr(trc.time, "sleep", lambda s: sleeps.append(s))
        monkeypatch.setattr(trc._S, "pace_interval", 1.0)
        monkeypatch.setattr(trc._S, "pace_next", trc.time.time() + 1.0)
        trc._pace()
        assert len(sleeps) == 1

    def test_a_429_backs_the_WHOLE_pacer_off(self, monkeypatch):
        """The avalanche: the thread that got the 429 always waited politely,
        while the other seventy-nine fired into the same closed window."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc.time, "sleep", lambda s: None)
        monkeypatch.setattr(trc._S, "pace_next", 0.0)
        trc._pace_cooldown(44)
        assert trc._S.pace_next >= trc.time.time() + 43

    def test_a_429_is_retried_until_the_window_reopens(self, monkeypatch):
        from src import testrail_client as trc
        sleeps: list[float] = []
        monkeypatch.setattr(trc.time, "sleep", lambda s: sleeps.append(s))
        monkeypatch.setattr(trc, "_pace", lambda: None)

        class _Resp:
            def __init__(self, code):
                self.status_code, self.ok = code, code == 200
                self.headers = {"Retry-After": "44"}
                self.text = "{}"

            def json(self):
                return {"ok": True}

        seq = [_Resp(429), _Resp(429), _Resp(200)]
        client = trc.TestRailClient.__new__(trc.TestRailClient)
        client._session = SimpleNamespace(get=lambda *a, **k: seq.pop(0))
        client.timeout = 5
        client._url = lambda e: e
        client.creds = SimpleNamespace(base_url="https://x")
        assert client._get("get_cases/1") == {"ok": True}
        # waited the full Retry-After each time, not a clipped 30s
        assert sleeps == [44, 44]

    def test_the_wait_is_still_capped(self, monkeypatch):
        """A hostile or buggy header must not stall a worker thread."""
        from src import testrail_client as trc
        sleeps: list[float] = []
        monkeypatch.setattr(trc.time, "sleep", lambda s: sleeps.append(s))
        monkeypatch.setattr(trc, "_pace", lambda: None)

        class _Resp:
            def __init__(self, code):
                self.status_code, self.ok = code, code == 200
                self.headers = {"Retry-After": "99999"}
                self.text = "{}"

            def json(self):
                return {}

        seq = [_Resp(429), _Resp(200)]
        client = trc.TestRailClient.__new__(trc.TestRailClient)
        client._session = SimpleNamespace(get=lambda *a, **k: seq.pop(0))
        client.timeout = 5
        client._url = lambda e: e
        client._get("get_cases/1")
        assert sleeps == [60]


class TestA429IsAWaitNeverAFailure:
    """2026-11-18: with the instance's quota used by something else, three 429s
    in a row were the norm, the request raised, and the suite's pages fetched
    so far were thrown away — 0 of 25 downloads after an hour."""

    @staticmethod
    def _client(monkeypatch, seq, sleeps):
        from src import testrail_client as trc
        monkeypatch.setattr(trc.time, "sleep", lambda s: sleeps.append(s))
        monkeypatch.setattr(trc, "_pace", lambda: None)
        monkeypatch.setattr(trc, "_pace_cooldown", lambda s: None)
        monkeypatch.setattr(trc, "_learn_limit", lambda body: None)
        client = trc.TestRailClient.__new__(trc.TestRailClient)
        client._session = SimpleNamespace(get=lambda *a, **k: seq.pop(0))
        client.timeout = 5
        client._url = lambda e: e
        return trc, client

    class _Resp:
        def __init__(self, code, retry="50", text="{}"):
            self.status_code, self.ok = code, code == 200
            self.headers = {"Retry-After": retry} if retry else {}
            self.text = text

        def json(self):
            return {"ok": True}

    def test_ten_refusals_in_a_row_are_waited_out(self, monkeypatch):
        sleeps: list[float] = []
        seq = [self._Resp(429)] * 10 + [self._Resp(200)]
        _trc, client = self._client(monkeypatch, seq, sleeps)
        assert client._get("get_cases/1") == {"ok": True}
        assert sleeps == [50] * 10

    def test_patience_still_ends(self, monkeypatch):
        sleeps: list[float] = []
        seq = [self._Resp(429)] * 1000
        trc, client = self._client(monkeypatch, seq, sleeps)
        with pytest.raises(trc.TestRailError):
            client._get("get_cases/1")
        assert sum(sleeps) >= trc._RATE_LIMIT_PATIENCE
        assert len(sleeps) <= trc._RATE_LIMIT_PATIENCE / 50 + 1

    def test_the_wait_comes_from_the_body_without_a_header(self, monkeypatch):
        sleeps: list[float] = []
        body = '{"error":"API Rate Limit Exceeded - 20 per minute maximum allowed. Retry after 49 seconds."}'
        seq = [self._Resp(429, retry=None, text=body), self._Resp(200)]
        _trc, client = self._client(monkeypatch, seq, sleeps)
        client._get("get_cases/1")
        assert sleeps == [49]


class TestCasePaginationAsksOnlyForWhatExists:
    """`get_cases` is the hot path — every number on the dashboard comes out of
    it — and it used to speculate five pages ahead, awaiting the whole batch
    before noticing the short page.  That was free while requests were cheap;
    against a 5/min cap each overshoot is a real ~3.5s.  Both halves are pinned
    here: every case still comes back, and nothing past the last page is ever
    requested."""

    def _client(self, pages):
        """A client whose `_get` replays *pages* and records what was asked."""
        from src import testrail_client as trc
        client = trc.TestRailClient.__new__(trc.TestRailClient)
        asked: list[str] = []

        def _get(endpoint):
            asked.append(endpoint)
            return pages[len(asked) - 1]

        client._get = _get
        return client, asked

    @staticmethod
    def _page(ids, nxt=None):
        return {"cases": [{"id": i} for i in ids], "_links": {"next": nxt}}

    def test_every_page_is_collected_in_order(self):
        nxt = "/api/v2/get_cases/1&suite_id=2&limit=250&offset={}"
        client, asked = self._client([
            self._page([1, 2], nxt.format(250)),
            self._page([3, 4], nxt.format(500)),
            self._page([5], None),
        ])
        assert [c["id"] for c in client.get_cases(1, 2)] == [1, 2, 3, 4, 5]
        assert len(asked) == 3

    def test_a_single_page_suite_costs_exactly_one_request(self):
        client, asked = self._client([self._page([1, 2, 3], None)])
        assert len(client.get_cases(1, 2)) == 3
        assert len(asked) == 1

    def test_nothing_is_requested_past_the_last_page(self):
        """The overshoot this replaces: a four-page suite used to cost six."""
        nxt = "get_cases/1&suite_id=2&limit=250&offset={}"
        client, asked = self._client([
            self._page(range(0, 250), nxt.format(250)),
            self._page(range(250, 500), nxt.format(500)),
            self._page(range(500, 750), nxt.format(750)),
            self._page(range(750, 900), None),
        ])
        assert len(client.get_cases(1, 2)) == 900
        assert len(asked) == 4

    def test_the_legacy_bare_list_shape_still_works(self):
        """Older TestRail deployments answer without a pagination envelope."""
        client, _ = self._client([[{"id": 1}, {"id": 2}]])
        assert [c["id"] for c in client.get_cases(1, 2)] == [1, 2]

    def test_a_next_link_that_returns_nothing_cannot_loop(self):
        """A self-referential `next` would otherwise never return — and at
        ~3.5s a request that is a warm-up that hangs instead of finishing."""
        forever = "get_cases/1&suite_id=2&limit=250&offset=250"
        client, asked = self._client(
            [self._page([1], forever)] + [self._page([], forever)] * 5)
        assert [c["id"] for c in client.get_cases(1, 2)] == [1]
        assert len(asked) == 2


class TestPrewarmSurvivesABadWindow:
    """A warm-up that failed used to claim the next six hours: `_WARMED_AT` was
    set upfront and never reset, so one rate-limit storm left every later
    session fetching lazily and serially long after TestRail had recovered.
    The progress hook has to keep reporting throughout, too — at the current cap
    a single suite can take a minute, and a box that stands still that long is
    indistinguishable from a dead one."""

    def _stub(self, monkeypatch, trc, cases):
        monkeypatch.setattr(trc, "resolve_project_id", lambda sid: 1)
        monkeypatch.setattr(trc, "fetch_cases", cases)
        monkeypatch.setattr(trc, "fetch_sections", lambda p, s: [])
        monkeypatch.setattr(trc, "fetch_labels", lambda p: {})
        monkeypatch.setattr(trc, "_WARMED_AT", 0.0)
        # The backoff counter is module state: without this the tests in this
        # class would inherit each other's failure streak and the hold times
        # would depend on execution order.
        monkeypatch.setattr(trc, "_warm_failures", 0)

    def test_a_failed_warmup_lets_the_next_one_retry_soon(self, monkeypatch):
        from src import testrail_client as trc

        def _boom(pid, sid):
            raise trc.TestRailError("429: rate limited")

        self._stub(monkeypatch, trc, _boom)
        trc.prefetch_all_suites([1, 2])
        held = trc._WARM_INTERVAL - (trc.time.time() - trc._WARMED_AT)
        assert 0 < held <= trc._WARM_RETRY_AFTER + 5

    def test_a_clean_warmup_holds_the_full_interval(self, monkeypatch):
        from src import testrail_client as trc
        self._stub(monkeypatch, trc, lambda p, s: [])
        trc.prefetch_all_suites([1, 2])
        held = trc._WARM_INTERVAL - (trc.time.time() - trc._WARMED_AT)
        assert held > trc._WARM_RETRY_AFTER

    def test_repeated_failures_back_off_instead_of_retrying_on_a_timer(
            self, monkeypatch):
        """A FIXED retry was part of what held the window shut: during a
        sustained storm every session threw the same 25 parallel tasks back at
        a cap that had not reopened.  Right for one bad window, wrong for a bad
        afternoon — so the hold doubles while the failures keep coming."""
        from src import testrail_client as trc

        def _boom(pid, sid):
            raise trc.TestRailError("429: rate limited")

        self._stub(monkeypatch, trc, _boom)
        held = []
        for _ in range(4):
            monkeypatch.setattr(trc, "_WARMED_AT", 0.0)
            trc.prefetch_all_suites([1, 2])
            held.append(trc._WARM_INTERVAL - (trc.time.time() - trc._WARMED_AT))

        assert held == sorted(held), held              # never shrinks
        assert held[1] > held[0] * 1.5, held           # actually doubles
        assert held[-1] <= trc._WARM_RETRY_MAX + 5     # and stays capped
        # A recovered TestRail must never be locked out for a whole TTL.
        assert trc._WARM_RETRY_MAX < trc._WARM_INTERVAL

    def test_a_clean_warmup_clears_the_backoff(self, monkeypatch):
        """Otherwise one bad afternoon would keep punishing the next morning."""
        from src import testrail_client as trc

        def _boom(pid, sid):
            raise trc.TestRailError("429: rate limited")

        self._stub(monkeypatch, trc, _boom)
        trc.prefetch_all_suites([1, 2])
        assert trc._warm_failures == 1

        monkeypatch.setattr(trc, "_WARMED_AT", 0.0)
        monkeypatch.setattr(trc, "fetch_cases", lambda p, s: [])
        trc.prefetch_all_suites([1, 2])
        assert trc._warm_failures == 0

    def test_progress_keeps_reporting_while_a_download_runs(self, monkeypatch):
        import threading

        from src import testrail_client as trc
        monkeypatch.setattr(trc, "_PROGRESS_TICK", 0.05)
        blocked = threading.Event()

        def _slow(pid, sid):
            blocked.wait(0.4)
            return []

        self._stub(monkeypatch, trc, _slow)
        seen: list[tuple] = []
        trc.prefetch_all_suites([1], on_progress=lambda d, t, r: seen.append((d, t, r)))
        assert len(seen) >= 3           # ticked DURING the download, not only after
        assert seen[-1][0] == seen[-1][1]   # and ended on a complete count

    def test_a_dead_ui_callback_cannot_abort_the_download(self, monkeypatch):
        """Other sessions are waiting on this same download."""
        from src import testrail_client as trc
        self._stub(monkeypatch, trc, lambda p, s: [])

        def _dead(*_a):
            raise KeyboardInterrupt("session gone")

        trc.prefetch_all_suites([1], on_progress=_dead)   # must not raise

    def test_successful_requests_are_counted(self, monkeypatch):
        """The counter the loader uses as its heartbeat."""
        from src import testrail_client as trc
        monkeypatch.setattr(trc, "_pace", lambda: None)

        class _Resp:
            status_code, ok, text, headers = 200, True, "{}", {}

            def json(self):
                return {"ok": 1}

        client = trc.TestRailClient.__new__(trc.TestRailClient)
        client._session = SimpleNamespace(get=lambda *a, **k: _Resp())
        client.timeout = 5
        client._url = lambda e: e
        before = trc.requests_served()
        client._get("a")
        client._get("b")
        assert trc.requests_served() == before + 2


class TestDexterKnowsTheRuns:
    """Dexter's snapshot has to carry the same three runs the tab shows, on the
    same basis.  Production Sanity counted CASES here while the dashboard
    counted ROWS — the identical drift that once had Dexter quoting 91.9% where
    the screen said 95.2%."""

    def test_prod_sanity_is_row_based(self):
        """Taken from the Backlog's own Production Sanity rows and counted by
        `_regression_stats`, the one place rows become numbers.  The behaviour
        is pinned by TestDexterSeesEveryBU; this pins the wiring."""
        import inspect

        from src.ui import chat_assistant as ca
        src = inspect.getsource(ca.get_bu_coverage)
        assert "_run_frames(bl.RUN_PS" in src
        assert "_regression_stats(ps)" in src

    def test_small_nr_is_filtered_not_re_expanded(self):
        """The Small NR rows are the Backlog's — which filters the regression
        payload — and nothing here expands a baseline a second time for a run.
        (The previous version of this test checked for the string
        `_small_nr_cases(scope)`: the string was there, and the function raised
        on every BU the Backlog covers.  Source text is not behaviour.)"""
        import inspect

        from src.ui import chat_assistant as ca
        src = inspect.getsource(ca.get_bu_coverage)
        assert "_run_frames(bl.RUN_SMALL" in src
        assert "member_label=" not in src

    def test_both_runs_reach_the_brief(self):
        import inspect

        from src.ui import chat_assistant as ca
        src = inspect.getsource(ca)
        assert '"small_no_regression":' in src
        assert "Small No-Regression run" in src
        assert "Production Sanity run" in src

    def test_the_brief_says_the_runs_do_not_add_up(self):
        """A subset and a separate baseline summed together is the one arithmetic
        error the snapshot invites if it stays silent."""
        import inspect

        from src.ui import chat_assistant as ca
        src = inspect.getsource(ca)
        assert "Never sum two runs" in src
        assert "already counted in it" in src


class TestNoImportCanRotInsideATry:
    """On 2026-07-30 `_tile_exports` was deleted while app.py still imported it
    — inside a function, inside a `try` whose handler was `pass`.  The import
    failed on every run for two months and nothing said so.  Linters cannot see
    a function-level import; this test resolves every one of them."""

    @staticmethod
    def _imports(path):
        import ast
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                for alias in node.names:
                    yield node.lineno, node.module, alias.name

    def test_every_from_import_resolves(self):
        import importlib
        import pathlib
        files = [pathlib.Path("app.py"), *pathlib.Path("src").rglob("*.py")]
        broken = []
        for f in files:
            for line, module, name in self._imports(f):
                if not module.startswith("src"):
                    continue
                mod = importlib.import_module(module)
                if name != "*" and not hasattr(mod, name):
                    try:
                        importlib.import_module(f"{module}.{name}")
                    except ImportError:
                        broken.append(f"{f}:{line} from {module} import {name}")
        assert not broken, broken


class TestOneTileFilter:
    """The download filtered its rows with an inline copy of the tile filter
    while the tests exercised `_category_rows`, so the tests could pass against
    a filter the export never ran.  Both now go through one function."""

    def test_the_download_uses_the_shared_filter(self):
        import inspect
        src = inspect.getsource(bl._csv_writer)
        assert "_rows_for_category(" in src
        assert '["_cat"] == category' not in src

    def test_the_filter_selects_and_drops_the_marker(self):
        ev = pd.DataFrame({"Case ID": [1, 2, 3],
                           "_cat": ["automated", "backlog", "automated"]})
        assert list(bl._rows_for_category(ev, "automated")["Case ID"]) == [1, 3]
        assert len(bl._rows_for_category(ev, "total")) == 3
        assert "_cat" not in bl._rows_for_category(ev, "backlog").columns
        assert bl._rows_for_category(pd.DataFrame(), "backlog").empty



class TestASecondVisitorSeesTheDownload:
    """When two sessions start together, the second used to find the download
    already claimed, return at once, and then wait on the per-suite locks with
    a loader that said nothing for minutes.  Seen live on 2026-09-26: a box
    stuck on "Expanding coverage rules" while another session downloaded."""

    def _stub(self, monkeypatch, trc, gate):
        import threading
        monkeypatch.setattr(trc, "resolve_project_id", lambda sid: 1)
        monkeypatch.setattr(trc, "fetch_cases", lambda p, s: gate.wait(2) or [])
        monkeypatch.setattr(trc, "fetch_sections", lambda p, s: [])
        monkeypatch.setattr(trc, "fetch_labels", lambda p: {})
        monkeypatch.setattr(trc, "_start_probe_window", lambda: None)
        monkeypatch.setattr(trc, "_PROGRESS_TICK", 0.05)
        monkeypatch.setattr(trc, "_WARMED_AT", 0.0)
        monkeypatch.setattr(trc, "_prefetch_progress", [0, 0])
        idle = threading.Event()
        idle.set()
        monkeypatch.setattr(trc, "_PREFETCH_IDLE", idle)

    def test_the_follower_reports_progress_and_waits_for_the_end(self, monkeypatch):
        import threading
        import time

        from src import testrail_client as trc
        gate = threading.Event()
        self._stub(monkeypatch, trc, gate)
        owner = threading.Thread(target=trc.prefetch_all_suites, args=([1, 2],))
        owner.start()
        time.sleep(0.2)                      # the owner has claimed the download
        seen: list[tuple] = []
        follower = threading.Thread(
            target=trc.prefetch_all_suites, args=([1, 2],),
            kwargs={"on_progress": lambda d, t, r: seen.append((d, t))})
        follower.start()
        time.sleep(0.3)
        assert follower.is_alive(), "the follower returned before the download ended"
        assert seen, "the follower showed no progress while it waited"
        gate.set()
        owner.join(3)
        follower.join(3)
        assert not follower.is_alive()

    def test_nothing_running_means_no_wait(self, monkeypatch):
        """Warm data must stay instant: the follow path only waits on a
        download that is actually in flight."""
        import threading
        import time

        from src import testrail_client as trc
        self._stub(monkeypatch, trc, threading.Event())
        monkeypatch.setattr(trc, "_WARMED_AT", time.time())       # warm, idle
        t0 = time.time()
        trc.prefetch_all_suites([1, 2])
        assert time.time() - t0 < 0.1


class TestARateLimitPauseIsNamed:
    """Live on 2026-09-26 the loader's request counter stood still for ~50 s
    at a time while the pool waited out TestRail's Retry-After.  A counter that
    stops reads as a hang; the same wait labelled reads as what it is."""

    def test_the_pause_is_reported_while_it_lasts(self, monkeypatch):
        from src import rules_engine as eng
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "cooldown_until", 0.0)
        monkeypatch.setattr(trc._S, "pace_next", 0.0)
        monkeypatch.setattr(trc._S, "pace_epoch", trc._S.pace_epoch)
        assert eng._pause_note() == ""
        trc._pace_cooldown(45)
        assert "resuming in 4" in eng._pause_note()

    def test_it_disappears_when_the_window_reopens(self, monkeypatch):
        import time

        from src import rules_engine as eng
        from src import testrail_client as trc
        monkeypatch.setattr(trc._S, "cooldown_until", time.time() - 1)
        assert trc.cooldown_remaining() == 0.0
        assert eng._pause_note() == ""


class TestDexterSeesEveryBU:
    """From 2026-08-14 to 2026-09-26 `get_bu_coverage` raised in its NORMAL
    path — Small NR read `exp_base`, assigned only in the fallback — and the
    snapshot silently dropped every BU the Backlog covers.  Every existing test
    exercised the fallback.  These exercise the path production takes."""

    def _wire(self, monkeypatch, runs, calls=None):
        from src.ui import backlog_tab as blt
        from src.ui import chat_assistant as ca
        from src.ui import coverage_tab as cov
        raw = pd.DataFrame([{"case_id": c, "suite_id": 16093, "deprecated": False,
                             "section_path": "Checkout"} for c in (1, 2, 3)])
        auto = pd.DataFrame([{"case_id": 1, "bu": "Drogas",
                              "country_label": "LV", "device": "Desktop"}])
        monkeypatch.setattr(ca, "evaluate_rules",
                            lambda key: SimpleNamespace(raw_cases=raw, automated=auto))
        monkeypatch.setattr(cov, "_filter_to_bu_countries", lambda nd, rules: (nd, 0))
        monkeypatch.setattr(cov, "_coverage_table", lambda *a, **k: (pd.DataFrame(), None))

        def _run_data(run, scope):
            if calls is not None:
                calls.append((run, scope))
            return pd.DataFrame(), runs.get(run, {}), {}

        monkeypatch.setattr(blt, "_run_data", _run_data)
        return ca, blt

    @staticmethod
    def _rows(*cats):
        return pd.DataFrame([{"case_id": i, "country_label": "LV", "device": "Desktop",
                              "category": c} for i, c in enumerate(cats, 1)])

    def test_the_normal_path_answers_with_all_three_runs(self, monkeypatch):
        from src.ui import backlog_tab as blt
        runs = {
            blt.RUN_BIG:   {("Drogas", "website"): self._rows("automated", "backlog", "automated")},
            blt.RUN_SMALL: {("Drogas", "website"): self._rows("automated")},
            blt.RUN_PS:    {("Drogas", "website"): self._rows("automated", "backlog")},
        }
        ca, _ = self._wire(monkeypatch, runs)
        out = ca.get_bu_coverage("Drogas")
        assert "error" not in out, out
        assert out["regression_baseline"]["automated_rows"] == 2
        assert out["regression_baseline"]["total_rows"] == 3
        assert out["small_no_regression"]["total_rows"] == 1
        assert out["production_sanity"]["coverage_pct"] == 50.0

    def test_each_run_is_read_once_per_snapshot_not_once_per_bu(self, monkeypatch):
        """A cache hit is a full copy of the payload; per BU it was a dozen."""
        from src.ui import backlog_tab as blt
        rows = self._rows("automated")
        runs = {r: {("Drogas", "website"): rows} for r in (blt.RUN_BIG, blt.RUN_SMALL, blt.RUN_PS)}
        calls: list = []
        ca, _ = self._wire(monkeypatch, runs, calls)
        frames: dict = {}
        for _ in range(3):
            ca.get_bu_coverage("Drogas", _frames=frames)
        assert sorted(calls) == sorted({(r, "website") for r in runs})


class TestPreBuildsNeverBlockAClick:
    """Measured live: 196 s of pre-building AFTER the dashboard was on screen,
    during which every click waited.  The pre-builds now run in a thread."""

    def test_it_returns_at_once_and_builds_in_the_background(self, monkeypatch):
        import threading
        import time

        from src import rules_engine as eng
        started, release = threading.Event(), threading.Event()

        def _slow():
            started.set()
            release.wait(2)

        monkeypatch.setattr(eng, "_prebuild_derived", _slow)
        t0 = time.time()
        assert eng.prebuild_in_background() is True
        assert time.time() - t0 < 0.2          # the caller did not wait
        assert started.wait(1)                  # but the work did start
        release.set()

    def test_only_one_runs_at_a_time(self, monkeypatch):
        """Sessions finishing a load together must not each start one."""
        import threading

        from src import rules_engine as eng
        release = threading.Event()
        monkeypatch.setattr(eng, "_prebuild_derived", lambda: release.wait(2))
        assert eng.prebuild_in_background() is True
        assert eng.prebuild_in_background() is False
        release.set()
        for _ in range(50):                     # let the first one finish
            if eng._PREBUILD_LOCK.acquire(blocking=False):
                eng._PREBUILD_LOCK.release()
                break
            import time
            time.sleep(0.02)
        else:
            raise AssertionError("the pre-build never released its lock")

    def test_nothing_it_calls_needs_a_session(self):
        """A background thread has no ScriptRunContext: session_state or a
        widget anywhere under these would fail there, silently."""
        import ast
        import pathlib

        def reach(path, root):
            tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
            funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
            seen, todo = set(), [root]
            while todo:
                f = todo.pop()
                if f in seen or f not in funcs:
                    continue
                seen.add(f)
                for c in ast.walk(funcs[f]):
                    if isinstance(c, ast.Call):
                        name = ast.unparse(c.func)
                        assert "session_state" not in name, (path, f, name)
                        assert not name.startswith(("st.columns", "st.markdown",
                                                    "st.caption", "st.write")), (path, f, name)
                        if isinstance(c.func, ast.Name):
                            todo.append(c.func.id)
            return seen

        assert "get_bu_coverage" in reach("src/ui/chat_assistant.py", "_build_coverage_brief")
        assert "_evidence_frame" in reach("src/ui/backlog_tab.py", "_tile_evidence")
        assert "_build_tile_evidence" in reach("src/ui/backlog_tab.py", "_tile_evidence")


class TestDexterPromisesOnlyWhatItCanDo:
    """After the run tools went, the welcome text still offered "runs, bugs or
    flaky tests" and suggested "Open bugs in Watsons Turkey" — an invitation
    to a question it can only decline."""

    def test_the_welcome_text_does_not_offer_removed_capabilities(self):
        import inspect

        from src.ui import chat_assistant as ca
        src = inspect.getsource(ca._render_chat_panel).lower()
        for word in ("runs, bugs", "flaky", "open bugs"):
            assert word not in src, word


class TestExtendedProdSanity:
    """Extended Production Sanity: cases labelled `ext_prod_sanity`, built
    like Production Sanity, every BU listed, and its cases with the Jira bugs
    their refs cite."""

    _rule = staticmethod(TestProdSanityBaseline._rule)

    def test_membership_comes_from_its_own_label(self):
        raw = pd.DataFrame([
            _case(case_id=1, labels=["big_regr_desktop", "prod_sanity"]),
            _case(case_id=2, labels=["big_regr_desktop", "ext_prod_sanity"]),
        ])
        out = bl._expand_baseline(raw, [self._rule()], member_label="ext_prod_sanity")
        assert set(out["case_id"]) == {2}

    def test_the_combined_view_takes_either_label_once(self):
        raw = pd.DataFrame([
            _case(case_id=1, labels=["big_regr_desktop", "prod_sanity"]),
            _case(case_id=2, labels=["big_regr_desktop", "ext_prod_sanity"]),
            _case(case_id=3, labels=["big_regr_desktop", "prod_sanity", "ext_prod_sanity"]),
            _case(case_id=4, labels=["big_regr_desktop"]),
        ])
        both = bl._expand_baseline(raw, [self._rule()],
                                   member_label=("prod_sanity", "ext_prod_sanity"))
        assert sorted(both["case_id"]) == [1, 2, 3]          # case 3 once, not twice

    def test_it_is_a_run_of_its_own(self):
        assert bl.RUNS[-1] == bl.RUN_EXT == "Extended Production Sanity"
        assert "ext_prod_sanity" in bl._RUN_MEANING[bl.RUN_EXT]

    def test_every_bu_is_listed_in_the_usual_order(self, monkeypatch):
        monkeypatch.setattr(bl, "_scoped_bus", lambda: [
            ("Drogas", "website"), ("Superdrug", "website"), ("Microservices", "next_gen")])
        summary = pd.DataFrame([{**dict.fromkeys(bl._SUMMARY_COLUMNS, 0), "BU": "Superdrug",
                                 "Scope": "Website", "Total": 2, "Automated": 2,
                                 "Coverage %": 100.0, "Coverage excl. Partially %": 100.0}])
        out = bl._with_every_bu(summary)
        assert list(zip(out["BU"], out["Scope"])) == [
            ("Drogas", "Website"), ("Superdrug", "Website"), ("Microservices", "Microservices")]
        assert out.set_index("BU").loc["Drogas", "Total"] == 0
        assert out.set_index("BU").loc["Superdrug", "Total"] == 2

    def test_a_bu_with_no_case_shows_a_dash_not_a_red_zero(self):
        df = pd.DataFrame([
            {"BU": "Drogas", "Scope": "Website", "Total": 4, "Automated": 4, "Backlog": 0,
             "Coverage %": 100.0, "Coverage excl. Partially %": 100.0},
            {"BU": "Kruidvat", "Scope": "Website", "Total": 0, "Automated": 0, "Backlog": 0,
             "Coverage %": 0.0, "Coverage excl. Partially %": 0.0},
        ])
        out = bl._summary_table_html(df, ["Total", "Automated", "Backlog"])
        kruidvat = out[out.index("Kruidvat"):]
        assert "—</span>" in kruidvat and "0.0%" not in kruidvat
        assert "100.0%" in out                                  # a real row is untouched

    def test_a_case_s_automation_reads_in_the_dashboard_s_words(self):
        assert bl._case_automation(["automated", "automated"]) == "Automated"
        assert bl._case_automation(["backlog"]) == "Backlog"
        assert bl._case_automation(["automated", "backlog", "backlog"]) == "Automated on 1 of 3"

    def test_one_bad_jira_key_does_not_hide_the_others(self, monkeypatch):
        from src import jira_client as jc
        calls = []

        def search(jql, fields, max_pages=50):
            calls.append(jql)
            if "BAD-1" in jql:
                raise jc.QueryRejected("Jira search answered 400")
            keys = [k.strip('"') for k in jql[len("key in ("):-1].split(", ")]
            return [{"key": k, "fields": {"summary": f"t {k}", "status": {"name": "Done"}}}
                    for k in keys]

        monkeypatch.setattr(jc, "available", lambda: True)
        monkeypatch.setattr(jc, "search_all", search)
        out = bl._jira_issues.__wrapped__(("SD20-1", "BAD-1", "TPS20-2"))
        assert set(out) == {"SD20-1", "TPS20-2"}
        assert out["SD20-1"] == {"summary": "t SD20-1", "status": "Done"}
        assert calls[0] == 'key in ("SD20-1", "BAD-1", "TPS20-2")'      # one call first

    def test_unreachable_jira_is_not_cached_as_no_bugs(self, monkeypatch):
        from src import jira_client as jc
        monkeypatch.setattr(jc, "available", lambda: True)

        def down(*a, **k):
            raise RuntimeError("Jira search answered 503")

        monkeypatch.setattr(jc, "search_all", down)
        with pytest.raises(RuntimeError):
            bl._jira_issues.__wrapped__(("SD20-1",))

    def test_cases_and_their_bugs_render_in_nested_dropdowns(self):
        from streamlit.testing.v1 import AppTest

        def page():
            import pandas as pd

            from src.ui import backlog_tab as bl
            cases = {("Drogas", "website"): [
                {"case_id": 11, "title": "Checkout", "automation": "Automated",
                 "url": "https://t/index.php?/cases/view/11", "refs": ["DRG20-5", "XYZ-9"]},
                {"case_id": 12, "title": "Search", "automation": "Automated",
                 "url": "https://t/index.php?/cases/view/12", "refs": []}]}
            saved = bl._ext_cases, bl._jira_issues
            bl._ext_cases = lambda: cases
            bl._jira_issues = lambda keys: {"DRG20-5": {"summary": "Voucher", "status": "Done"}}
            try:
                bl._ext_case_list(pd.DataFrame([{"BU": "Drogas", "Scope": "Website"},
                                                {"BU": "Kruidvat", "Scope": "Website"}]))
            finally:
                bl._ext_cases, bl._jira_issues = saved

        at = AppTest.from_function(page, default_timeout=30)
        at.run()
        assert not at.exception, at.exception
        labels = [e.label for e in at.expander]
        assert labels[0] == "**Drogas** · 2 cases" and "**Kruidvat** · 0 cases" in labels
        # only the case with refs gets a dropdown, inside its BU's
        assert [lb for lb in labels if lb.startswith("🐞")] == [
            "🐞 C11 · Checkout · 2 Jira bugs"]
        bugs = at.dataframe[1].value
        assert bugs["Title"].tolist() == ["Voucher", "title not available"]


    def test_coverage_offers_each_sanity_suite_and_both_and_no_total(self):
        from src.ui import coverage_tab as cov
        assert cov._VIEW_OPTIONS == ["📋 Big No-Regression", "🔥 Smoke", "🚀 Production Sanity",
                                     "🧩 Extended Production Sanity",
                                     "🔗 Production + Extended Sanity"]
        assert cov._VIEW_DEFAULT_INDEX == 0                  # the baseline, as before
        assert cov._SANITY_VIEWS[cov._VIEW_PS][0] == ("prod_sanity",)
        assert cov._SANITY_VIEWS[cov._VIEW_EXT][0] == ("ext_prod_sanity",)
        assert cov._SANITY_VIEWS[cov._VIEW_BOTH][0] == ("prod_sanity", "ext_prod_sanity")


class TestSmoke:
    """Smoke = the regression baseline's cases with priority Highest: a subset
    of Big No-Regression, filtered like Small No-Regression, never re-expanded."""

    def test_highest_cases_are_the_members(self, monkeypatch):
        raw = pd.DataFrame({"case_id": [1, 2, 3, 4],
                            "priority_label": ["Highest", "High", "highest", None]})
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, pd.DataFrame(), []))
        assert bl._smoke_cases.__wrapped__("website") == {1, 3}

    def test_the_run_narrows_the_regression_rows(self, monkeypatch):
        exp = pd.DataFrame({"case_id": [1, 1, 2], "country_label": ["LV", "LT", "LV"],
                            "device": ["Desktop"] * 3,
                            "category": ["automated", "backlog", "automated"]})
        monkeypatch.setattr(bl, "_backlog_data", lambda: (
            pd.DataFrame(), {("Drogas", "website"): exp}, {}))
        monkeypatch.setattr(bl, "_smoke_cases", lambda scope: {1})
        monkeypatch.setitem(bl._SUBSET_RUNS, bl.RUN_SMOKE, bl._smoke_cases)
        summary, rows, _auto = bl._run_data(bl.RUN_SMOKE, "website")
        assert rows[("Drogas", "website")]["case_id"].tolist() == [1, 1]
        row = summary.iloc[0]
        assert (row["Total"], row["Automated"], row["Coverage %"]) == (2, 1, 50.0)

    def test_it_sits_after_the_regression_runs(self):
        assert bl.RUNS[:3] == [bl.RUN_BIG, bl.RUN_SMALL, bl.RUN_SMOKE]
        assert "Highest" in bl._RUN_MEANING[bl.RUN_SMOKE]



class TestCoverageReadsOneBu:
    def test_the_slice_is_the_bu_s_own_cases_and_rows(self, monkeypatch):
        """Cached per BU, so a click copies one BU's rows, not the scope's."""
        from types import SimpleNamespace

        from src.ui import coverage_tab as cov
        rule = SimpleNamespace(bu="Drogas", scope="website", suite_id=1, countries_filter=[],
                               country_field_label="multi_countries")
        raw = pd.DataFrame({"case_id": [1, 2, 3], "suite_id": [1, 1, 2],
                            "deprecated": [False, True, False], "multi_countries": [[]] * 3})
        auto = pd.DataFrame({"case_id": [1, 1, 3], "bu": ["Drogas", "Drogas", "Kruidvat"],
                             "country_label": ["LV", "LV", "NL"], "device": ["Desktop"] * 3})
        monkeypatch.setattr(cov, "_load_scope", lambda scope: (raw, auto, [rule]))
        status, cases, rows = cov._bu_frames.__wrapped__("website", "Drogas")
        assert status == "ok"
        assert cases["case_id"].tolist() == [1]                 # its suite, not deprecated
        assert rows["case_id"].tolist() == [1]                  # its rows, deduplicated
        assert cov._bu_frames.__wrapped__("website", "Nobody")[0] == "no bu cases"


class TestOverviewMobileApp:
    """The Overview counts the Mobile App in the Backlog's unit (2026-10-06)."""

    def test_each_automated_case_counts_per_platform_and_market(self):
        from src.ui import overview_tab as ov
        auto = pd.DataFrame([
            # one case automated by two tools, its OS field saying iOS only
            {"bu": "Drogas", "case_id": 1, "country_label": "Drogas", "device": "iOS",
             "framework": "a", "priority_label": "Highest"},
            {"bu": "Drogas", "case_id": 1, "country_label": "Drogas", "device": "iOS",
             "framework": "b", "priority_label": "Highest"},
            {"bu": "Watsons Turkey", "case_id": 2, "country_label": "Watsons Turkey",
             "device": "Unspecified", "framework": "a", "priority_label": "High"},
        ])
        out = ov._mapp_rows(auto)
        assert sorted(zip(out["case_id"], out["country_label"], out["device"])) == [
            (1, "DRG LT", "Android"), (1, "DRG LT", "iOS"),
            (1, "DRG LV", "Android"), (1, "DRG LV", "iOS"),
            (2, "Watsons Turkey", "Android"), (2, "Watsons Turkey", "iOS")]
        assert len(ov.metrics.select_smoke(out)) == 4          # the Highest case, 4 rows

    def test_the_filter_lists_the_app_markets(self):
        from src.ui import overview_tab as ov
        tree = ov._bu_country_map("mobile_app")
        assert tree["Drogas"] == ["DRG LV", "DRG LT"]
        assert tree["Watsons Turkey"] == ["Watsons Turkey"]

    @staticmethod
    def _cards(monkeypatch, scope, prod_sanity):
        """The card titles the Overview draws for *scope*."""
        from src.ui import global_filter
        from src.ui import overview_tab as ov
        bu = "Drogas"
        auto = pd.DataFrame([{"bu": bu, "case_id": 1, "country_label": bu,
                              "device": "Desktop", "priority_label": "Highest",
                              "is_regression": True, "is_prod_sanity": prod_sanity}])
        monkeypatch.setattr(global_filter, "current", lambda: (scope, None))
        monkeypatch.setattr(ov, "evaluate_rules",
                            lambda names: SimpleNamespace(automated=auto))
        monkeypatch.setattr(ov, "_mapp_rows", lambda df: df)
        monkeypatch.setattr(ov, "_sanity_rows", lambda s: auto)
        monkeypatch.setattr(ov, "_bu_country_map", lambda s: {bu: [bu]})
        drawn = []
        monkeypatch.setattr(ov, "_metric_card",
                            lambda title, *a, **k: drawn.append(title))
        ov.render()
        return drawn

    def test_no_production_sanity_card_where_the_suite_does_not_exist(self, monkeypatch):
        """The Mobile App has no Production Sanity suite: a permanent "0" card
        would read as nothing covered."""
        assert self._cards(monkeypatch, "mobile_app", False) == [
            "Smoke Suite", "All Automated"]

    def test_a_labelled_case_still_shows_its_card(self, monkeypatch):
        assert "Production Sanity" in self._cards(monkeypatch, "mobile_app", True)

    def test_the_website_keeps_its_production_sanity_card(self, monkeypatch):
        assert "Production Sanity" in self._cards(monkeypatch, "website", False)


class TestTrekpleisterOwnsItsAutomation:
    """TP shares KV's suite: only TP's own field and Playwright on TP say a
    script exists for a TP row (2026-10-13)."""

    @staticmethod
    def _rules():
        tp_java = SimpleNamespace(bu="Trekpleister", scope="website", suite_id=722,
                                  countries_filter=["TP"], country_labels={"TP": "NL"},
                                  status_field_label="Automation Status TP",
                                  country_field_label="multi_countries", labels_filter=[])
        tp_pw = SimpleNamespace(**{**vars(tp_java), "status_field_label": "Automation Status",
                                   "labels_filter": ["playwright"]})
        return [tp_java, tp_pw]

    def _category(self, **over):
        raw = pd.DataFrame([_case(suite_id=722, multi_countries=["KVN", "TP"],
                                  **{"status_Automation Status TP": "Not automated", **over})])
        out = bl._classify_expanded(bl._expand_baseline(raw, self._rules()), pd.DataFrame())
        return out["category"].tolist()

    def test_there_are_no_testim_rules_for_trekpleister(self):
        from src.bu_rules import ALL_RULES
        assert {r.framework for r in ALL_RULES if r.bu == "Trekpleister"} == {"java", "playwright"}

    def test_tp_s_own_field_counts_on_any_case_type(self):
        """Functional cases automated for TP count, like ICI's and TPS's."""
        from src.bu_rules import ALL_RULES
        tp = next(r for r in ALL_RULES if r.name == "TKP JAVA")
        assert tp.type_filter == []

    def test_a_kv_testim_script_does_not_make_a_tp_row_partial(self):
        # the TestIM fields are not TP's any more, so they cannot speak for it
        assert self._category(**{"status_Automation Status Testim Desktop": "Automated UAT"}) == [
            "backlog"]

    def test_the_generic_status_needs_the_playwright_label(self):
        assert self._category(**{"status_Automation Status": "Automated"}) == ["backlog"]
        assert self._category(labels=["big_regr_desktop", "playwright"],
                              **{"status_Automation Status": "Automated"}) == ["partially_automated"]

    def test_an_ungated_field_still_counts(self):
        rule = SimpleNamespace(bu="ICI Paris XL", scope="website", suite_id=30122,
                               countries_filter=["IPXL NL"], country_labels={"IPXL NL": "NL"},
                               status_field_label="Automation Status",
                               country_field_label="multi_countries", labels_filter=[])
        raw = pd.DataFrame([_case(suite_id=30122, multi_countries=["IPXL NL"],
                                  **{"status_Automation Status": "Automated"})])
        assert bool(bl._expand_baseline(raw, [rule])["_tool_automated"].all())


class TestOneTestRailAccount:
    """The pool of accounts is gone: measured on 2026-09-26 (four accounts)
    and 2026-11-11 (three), the download moved ~20 requests/minute IN TOTAL —
    one account's cap — so TestRail limits the instance, not the user, and the
    extra accounts bought nothing but 429s."""

    @staticmethod
    def _secrets(monkeypatch, values):
        from src import testrail_client as trc
        monkeypatch.setattr(trc.st, "secrets", values)

    def test_the_main_account_is_all_it_reads(self, monkeypatch):
        from src import testrail_client as trc
        self._secrets(monkeypatch, {
            "TESTRAIL_URL": "https://x/", "TESTRAIL_USER": "a@x", "TESTRAIL_API_KEY": "k",
            "TESTRAIL_USER_1": "b@x", "TESTRAIL_API_KEY_1": "k1"})
        creds = trc.TestRailCredentials.from_secrets()
        assert (creds.base_url, creds.user, creds.api_key) == ("https://x", "a@x", "k")

    def test_missing_or_blank_credentials_say_so(self, monkeypatch):
        import pytest

        from src import testrail_client as trc
        self._secrets(monkeypatch, {"TESTRAIL_URL": "https://x"})
        with pytest.raises(trc.TestRailError):
            trc.TestRailCredentials.from_secrets()
        self._secrets(monkeypatch, {"TESTRAIL_URL": "https://x", "TESTRAIL_USER": " ",
                                    "TESTRAIL_API_KEY": "k"})
        with pytest.raises(trc.TestRailError):
            trc.TestRailCredentials.from_secrets()

    def test_concurrent_callers_share_one_client(self, monkeypatch):
        """The warm-up's suite workers all reach the client at once."""
        import threading

        from src import testrail_client as trc
        built: list[int] = []
        monkeypatch.setattr(trc, "_CLIENT", None)
        monkeypatch.setattr(trc.TestRailCredentials, "from_secrets",
                            classmethod(lambda cls: built.append(1)
                                        or trc.TestRailCredentials("https://x", "a", "k")))
        monkeypatch.setattr(trc.TestRailClient, "_make_session", lambda self, c: object())
        seen: list = []
        threads = [threading.Thread(target=lambda: seen.append(trc._get_client()))
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert built == [1] and len({id(c) for c in seen}) == 1

    def test_the_pace_is_one_accounts(self):
        """No multiplier left anywhere in the pacer."""
        from src import testrail_client as trc
        trc._repace()
        assert abs(60 / trc._S.pace_interval
                   - trc._paced_per_account(trc._effective_limit())) < 1e-9
