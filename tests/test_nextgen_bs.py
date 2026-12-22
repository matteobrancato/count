"""Next Gen, read from BrowserStack and counted like the Website.

What is tested is what would make it dangerous: that it can only READ, that a reply
it does not understand is an error and never a table of zeros, that no case is
dropped without being listed, and that its figures go through the Backlog's own
table, window and downloads instead of a second version of them."""
from __future__ import annotations

import inspect
import re
import types

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from src import nextgen_bs as ng
from src.ui import backlog_tab as bl
from src.ui import coverage_tab, data_quality
from src.ui import global_filter as gf


def _raw(ident="C1", *, status="Automated", type_="API", prio="High",
         tags=("big_regr_desktop",), applies=(), covered=(), **fields):
    """A test case as the documented API returns it."""
    cf = [{"name": "Automation Status", "value": status},
          {"name": "multi_countries", "value": list(applies)},
          {"name": "Java Country Coverage", "value": list(covered)}]
    cf += [{"name": k.replace("_", " "), "value": v} for k, v in fields.items()]
    return {"identifier": ident, "title": f"Title {ident}", "folder_id": 7, "case_type": type_,
            "priority": prio, "tags": list(tags), "custom_fields": cf, "steps": ["heavy"]}


def _case(*args, **kw) -> ng.Case:
    return ng.parse(_raw(*args, **kw))


def _cats(rows):
    return {(r.case_id, r.country_label): r.category for r in rows.itertuples()}


class _Resp:
    def __init__(self, payload=None, status=200, headers=None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}
        self.ok = status < 400

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _folders(*folders, nxt=None):
    return _Resp({"success": True, "folders": [
        {"id": i, "name": name, "parent_id": parent, "sub_folders_count": subs}
        for i, name, parent, subs in folders], "info": {"next": nxt}})


def _page(cases, *, count=None, nxt=None):
    return _Resp({"success": True, "test_cases": cases,
                  "info": {"count": len(cases) if count is None else count, "next": nxt}})


@pytest.fixture
def api(monkeypatch):
    """Answers for `requests.get`, in order; records what was asked."""
    asked: list[tuple[str, dict]] = []
    answers: list = []

    def get(url, **kw):
        asked.append((url, kw))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(ng, "_all_secrets", lambda: {"BROWSERSTACK_USERNAME": "someone",
                                                     "BROWSERSTACK_ACCESS_KEY": "s3cr3t"})
    monkeypatch.setattr(ng.requests, "get", get)
    monkeypatch.setattr(ng.time, "sleep", lambda _s: None)
    caches = (ng._fetch_raw, ng._fetch_folders, ng.rows_by_bu, ng.rows_by_service)
    for cache in caches:
        cache.clear()
    yield types.SimpleNamespace(asked=asked, answers=answers)
    for cache in caches:
        cache.clear()


@pytest.fixture
def project(monkeypatch):
    """Next Gen made of the given cases, in the folders each names."""
    def install(cases, paths=None):
        monkeypatch.setattr(ng, "load", lambda: (list(cases), 1_797_840_000.0))
        monkeypatch.setattr(ng, "folder_paths", lambda: paths or {7: "Baseline > Stock"})
        monkeypatch.setattr(ng, "configured", lambda: True)
        ng.rows_by_bu.clear()
        ng.rows_by_service.clear()
        bl._build_tile_evidence.clear()
        data_quality._scan.clear()
    yield install
    for cache in (ng.rows_by_bu, ng.rows_by_service, bl._build_tile_evidence, data_quality._scan):
        cache.clear()


# ── it can only read ─────────────────────────────────────────────────────────
class TestReadOnly:
    def test_the_only_http_call_is_one_get(self):
        src = inspect.getsource(ng)
        assert re.findall(r"requests\.(get|post|put|patch|delete|request|Session)\(", src) == ["get"]
        assert not re.search(r"urllib|http\.client|httpx", src)

    def test_the_key_is_never_in_an_error(self, api):
        api.answers.append(_Resp(status=401))
        with pytest.raises(ng.BrowserStackError) as exc:
            ng.load()
        assert "s3cr3t" not in str(exc.value) and "BROWSERSTACK_ACCESS_KEY" in str(exc.value)


class TestTheKeysInTheSecrets:
    @pytest.mark.parametrize("secrets", [
        {"BROWSERSTACK_USERNAME": "u", "BROWSERSTACK_ACCESS_KEY": "k"},
        {"browserstack_user": "u", "BROWSERSTACK_API_KEY": "k"},
        {"browserstack": {"username": "u", "access_key": "k"}},
        # appended at the end of the file, so TOML puts them in the last table
        {"TESTRAIL_USER": "x", "automation_coefficient": {
            "default": 0.002, "BROWSERSTACK_USERNAME": "u", "BROWSERSTACK_ACCESS_KEY": "k",
            "next_gen": {"Drogas": 0.003}}},
    ])
    def test_they_are_found_wherever_they_were_written(self, monkeypatch, secrets):
        monkeypatch.setattr(ng, "_all_secrets", lambda: secrets)
        assert ng._credentials() == ("u", "k") and ng.configured()

    def test_another_service_s_key_is_never_taken(self, monkeypatch):
        monkeypatch.setattr(ng, "_all_secrets", lambda: {
            "TESTRAIL_USER": "x", "TESTRAIL_API_KEY": "y", "jira": {"username": "a", "api_key": "b"}})
        assert ng._credentials() == ("", "") and not ng.configured()

    def test_an_empty_value_is_not_set(self, monkeypatch):
        monkeypatch.setattr(ng, "_all_secrets", lambda: {"BROWSERSTACK_USERNAME": "u",
                                                         "BROWSERSTACK_ACCESS_KEY": "  "})
        assert not ng.configured()

    def test_the_diagnosis_names_them_and_never_shows_a_value(self, monkeypatch):
        monkeypatch.setattr(ng, "_all_secrets", lambda: {"BROWSERSTACK_USERNAME": "someone",
                                                         "BROWSERSTACK_PASS": "s3cr3t"})
        said = ng.setup_state()
        assert "access key MISSING" in said and "BROWSERSTACK_PASS" in said
        assert "someone" not in said and "s3cr3t" not in said


# ── reading ──────────────────────────────────────────────────────────────────
class TestReading:
    def test_every_page_is_read_and_a_case_is_counted_once(self, api):
        api.answers += [_page([_raw("C1", applies=["WTR"], covered=["WTR"]), _raw("C2")],
                              count=3, nxt=2),
                        _page([_raw("C2"), _raw("C3")], count=3)]
        cases, read_at = ng.load()
        assert [c.ident for c in cases] == ["C1", "C2", "C3"] and read_at > 0
        assert [kw["params"]["p"] for _u, kw in api.asked] == [1, 2]
        assert api.asked[0][0].endswith("/api/v2/projects/PR-182/test-cases")

    def test_a_partial_list_is_an_error(self, api):
        api.answers.append(_page([_raw("C1", applies=["WTR"], covered=["WTR"])], count=2587))
        with pytest.raises(ng.BrowserStackError, match="Only 1 of the 2,587"):
            ng.load()

    def test_a_rate_limit_is_waited_out(self, api):
        api.answers += [_Resp(status=429, headers={"Retry-After": "2"}),
                        _page([_raw("C1", applies=["WTR"], covered=["WTR"])])]
        assert len(ng.load()[0]) == 1

    def test_an_unreachable_server_is_an_error(self, api):
        api.answers += [ng.requests.ConnectionError()] * ng._ATTEMPTS
        with pytest.raises(ng.BrowserStackError, match="not reachable"):
            ng.load()

    def test_no_case_is_an_error_not_an_empty_table(self, api):
        api.answers.append(_page([]))
        with pytest.raises(ng.BrowserStackError, match="no case"):
            ng.load()

    @pytest.mark.parametrize("broken, said", [
        ({"status": None}, "Automation Status"),
        ({"status": "8992766"}, "an Automated status"),       # an option id, not its name
        ({"applies": ()}, "multi_countries"),
        ({"covered": ()}, "Java Country Coverage"),
        ({"tags": ()}, "big_regr"),
        ({"type_": "Regression"}, "API case type"),
    ])
    def test_a_reply_without_a_counted_field_is_refused(self, api, broken, said):
        api.answers.append(_page([_raw(**{"applies": ["WTR"], "covered": ["WTR"], **broken})]))
        with pytest.raises(ng.BrowserStackError, match=said):
            ng.load()

    def test_the_refusal_shows_how_the_field_arrived(self, api):
        raw = _raw(covered=["WTR"])
        raw["custom_fields"][1] = {"name": "multi_countries", "value": None, "kind": "odd"}
        api.answers.append(_page([raw]))
        with pytest.raises(ng.BrowserStackError, match=r"multi_countries: in 1 cases.*'kind': 'odd'"):
            ng.load()

    def test_a_multi_select_sent_as_options_is_read(self):
        raw = _raw()
        raw["custom_fields"][1] = {"name": "multi_countries", "value": None,
                                   "options": [{"option_value": "WTR"}, {"option_value": "LV"}]}
        assert ng.parse(raw).applies == ("WTR", "LV")

    def test_steps_are_not_kept_in_the_cache(self):
        assert "steps" not in ng._slim(_raw())
        assert ng.parse(ng._slim(_raw(covered=["WTR"]))) == _case(covered=["WTR"])


class TestParsing:
    @pytest.mark.parametrize("raw", [
        ["KVN", "TPSUK"], "KVN, TPSUK", "KVN\nTPSUK", '["KVN", "TPSUK"]',
        [{"option_value": "KVN"}, {"value": "TPSUK"}]])
    def test_a_multi_select_is_read_in_any_shape(self, raw):
        assert ng._tokens(raw) == ("KVN", "TPS UK")

    @pytest.mark.parametrize("raw", [None, "", [], False])
    def test_an_empty_one_is_empty(self, raw):
        assert ng._tokens(raw) == ()

    def test_the_two_spellings_of_a_country_are_one(self):
        case = _case(applies=["TPS UK", "IPXL NL"], covered=["TPSUK", "IPXL  nl"])
        assert case.applies == case.covered

    def test_the_built_in_status_is_not_the_one_read(self):
        """BrowserStack's own field calls "Automated UAT" not automated."""
        raw = {**_raw(status="Automated UAT"), "automation_status": "not_automated"}
        assert ng.is_automated(ng.parse(raw))


class TestFolders:
    def test_the_tree_is_read_one_level_at_a_time(self, api):
        api.answers += [_folders((1, "[eLab] Baseline", None, 2)),
                        _folders((2, "Stock service", 1, 1), (3, "PDF > Generator", 1, 0)),
                        _folders((4, "Swagger", 2, 0))]
        paths = ng.folder_paths()
        assert paths == {1: "[eLab] Baseline", 2: "[eLab] Baseline > Stock service",
                         3: "[eLab] Baseline > PDF / Generator",
                         4: "[eLab] Baseline > Stock service > Swagger"}
        assert [u.split("/projects/PR-182/")[1] for u, _kw in api.asked] == [
            "folders", "folders/1/sub-folders", "folders/2/sub-folders"]    # 3 and 4 have none

    def test_a_folder_that_contains_itself_does_not_loop(self, api):
        api.answers += [_folders((1, "A", 2, 1)), _folders((2, "B", 1, 1)),
                        _folders((1, "A", 2, 1))]
        assert set(ng.folder_paths()) == {1, 2}

    def test_no_folder_is_an_error(self, api):
        api.answers.append(_folders())
        with pytest.raises(ng.BrowserStackError, match="no folder"):
            ng.folder_paths()


# ── the figures ──────────────────────────────────────────────────────────────
class TestTheWebsitesRule:
    def test_one_row_per_country_automated_here_or_elsewhere(self):
        rows = ng.baseline_rows([_case(applies=["WTR", "LV"], covered=["WTR"])])
        assert _cats(rows) == {("C1", "TR"): "automated", ("C1", "LV"): "partially_automated"}

    @pytest.mark.parametrize("status, category", [
        ("Not automated", "backlog"), ("Ready to be automated", "backlog"), ("Blocked", "backlog"),
        ("In progress", "in_progress"), ("To be updated", "to_be_updated"),
        ("Automation not applicable", "not_applicable"), (None, "unknown")])
    def test_the_status_decides_the_rest(self, status, category):
        rows = ng.baseline_rows([_case(applies=["WTR"], status=status)])
        assert list(rows["category"]) == [category]
        assert category in bl._CATEGORY_LABELS               # the Backlog's own word for it

    def test_the_case_type_changes_nothing(self):
        """The old scope counted API cases only: 41 automated ones read as partial."""
        rows = ng.baseline_rows([_case(type_="Regression", applies=["WTR"], covered=["WTR"])])
        assert list(rows["category"]) == ["automated"]

    def test_a_country_not_automated_yet_is_in_the_denominator(self):
        """The old scope took the countries from where a case was already automated."""
        rows = ng.baseline_rows([_case(applies=["WTR"], status="Not automated")])
        assert len(rows) == 1

    def test_a_country_automated_but_not_ticked_still_counts(self):
        rows = ng.baseline_rows([_case(applies=["LV"], covered=["LV", "LT"])])
        assert _cats(rows) == {("C1", "LV"): "automated", ("C1", "LT"): "automated"}

    def test_two_codes_of_one_country_are_one_row(self):
        """Latvia's second locale, as on the Website."""
        rows = ng.baseline_rows([_case(applies=["LV", "RU"], covered=["RU"])])
        assert _cats(rows) == {("C1", "LV"): "automated"}

    def test_superdrug_and_savers_are_two_bus_of_one_country(self):
        rows = ng.baseline_rows([_case(applies=["SD", "SV"], covered=["SD"])])
        assert dict(zip(rows["bu"], rows["category"])) == {
            "Superdrug": "automated", "Savers": "partially_automated"}
        assert set(rows["country_label"]) == {"GB"}

    def test_every_token_of_a_bu_has_a_country(self):
        assert set(ng._BU_OF_TOKEN) <= set(ng._ISO)

    def test_deprecated_and_untagged_cases_are_out(self):
        assert ng.baseline_rows([_case(applies=["WTR"], Deprecated=True),
                                 _case(applies=["WTR"], tags=())]).empty

    def test_a_country_of_no_bu_here_is_no_row(self):
        rows = ng.baseline_rows([_case(applies=["KVN", "XYZ"], covered=["XYZ"])])
        assert rows["bu"].tolist() == ["Kruidvat"]

    def test_a_case_of_no_bu_here_is_set_aside_and_never_a_gap(self):
        """It states its countries: it is not a case somebody forgot to fill in."""
        away = _case(applies=["XYZ"], covered=["XYZ"])
        assert ng.elsewhere(away)
        assert not ng.elsewhere(_case(applies=["KVN", "XYZ"]))
        assert not ng.elsewhere(_case(applies=[], covered=[]))       # no country: a gap


class TestNothingIsLeftOutInSilence:
    CASES = [_case("TC-1", status=None, tags=()),
             _case("C2", applies=(), status="Not automated"),
             _case("C3", applies=["WTR"], covered=()),
             ng.parse({**_raw("C4", tags=()), "custom_fields": [
                 {"name": "Big No-Regression", "value": True}]}),
             _case("C5", applies=["WTR"], status=None),
             _case("C7", applies=(), status="Automation not applicable")]

    def test_each_gap_is_listed_under_its_reason(self):
        gaps = ng.to_complete(self.CASES)
        assert {k: [c.ident for c in found] for k, found in gaps.items()} == {
            "no_country": ["C2"], "na_no_country": ["C7"], "no_coverage": ["C3"], "no_tag": ["C4"],
            "no_verdict": ["C5"], "no_status": ["TC-1"]}

    def test_a_regression_case_is_either_counted_or_listed(self):
        cases = [_case("C1", applies=["WTR"]), _case("C2", applies=())]
        counted = set(ng.baseline_rows(cases)["case_id"])
        listed = {c.ident for found in ng.to_complete(cases).values() for c in found}
        assert counted | listed == {"C1", "C2"}

    def test_the_utility_bar_counts_those_that_change_a_figure(self, project):
        project([*self.CASES, _case("C6", applies=["XYZ"])])
        assert data_quality.finding_count("next_gen") == 3                  # C2, C3, C5
        data = data_quality._scan("next_gen")
        assert data["elsewhere"]["cases"].tolist() == [1]
        shown = {k for k, _t, _d in data_quality._AFFECTS_FIGURES + data_quality._HYGIENE}
        assert set(data) - {"elsewhere"} <= shown                # no finding without a title

    def test_the_link_opens_the_case(self):
        assert ng.case_url(_case("C42")).endswith("/projects/4381624/folder/7/test-cases?q=C42")


# ── one table, one window, one download ──────────────────────────────────────
class TestItGoesThroughTheBacklogs:
    CASES = [_case("C1", applies=["KVN", "WTR", "SD"], covered=["KVN"]),
             _case("C2", applies=["KVBE", "WTR"], status="Blocked"),
             _case("C3", applies=["WTR"], covered=["WTR"])]

    def test_the_summary_has_the_backlogs_columns_and_adds_up(self, project):
        project(self.CASES)
        summary, by_bu, _auto = bl._run_data(bl.RUN_BIG, "next_gen")
        assert summary["BU"].tolist() == ["Kruidvat", "Superdrug", "Watsons Turkey"]
        assert set(summary["Scope"]) == {"Next Gen"}
        cats = ["Automated", "Backlog", "In Progress", "Partially Automated", "To be Updated",
                "Not Applicable", "Unknown"]
        assert (summary[cats].sum(axis=1) == summary["Total"]).all()
        assert not {"Java", "TestIM", "Playwright"} & set(summary.columns)
        assert set(by_bu) == {(b, "next_gen") for b in summary["BU"]}

    def test_the_total_is_the_rows_not_an_average_of_percentages(self, project):
        project(self.CASES)
        _summary, by_bu, _auto = bl._run_data(bl.RUN_BIG, "next_gen")
        total = bl._total_row(by_bu, "next_gen")
        assert (total["Total"], total["Automated"], total["Coverage %"]) == (6, 2, 33.3)

    def test_the_total_row_opens_nothing(self, project):
        project(self.CASES)
        summary, by_bu, _auto = bl._run_data(bl.RUN_BIG, "next_gen")
        out = bl._summary_table_html(summary, ["Total", "Automated", "Backlog"], clickable=True,
                                     total=bl._total_row(by_bu, "next_gen"))
        last = out[out.rindex("<tr"):]
        assert "class='total'" in last and "All Business Units" in last
        assert "data-bu" not in last and "<button" not in last
        assert out.count("data-bu") == 2 * len(summary)

    def test_every_tile_downloads_its_own_rows(self, project):
        project(self.CASES)
        _summary, by_bu, _auto = bl._run_data(bl.RUN_BIG, "next_gen")
        ev = bl._tile_evidence("Watsons Turkey", "next_gen")
        s = bl._stats(by_bu[("Watsons Turkey", "next_gen")], ng.pd.DataFrame())
        for cat, _label in bl._EXPORT_CATEGORIES:
            assert len(bl._rows_for_category(ev, cat)) == s[cat], cat
        row = ev[ev["Case ID"] == "C1"].iloc[0]
        assert (row["Category"], row["Area"]) == ("Partially Automated", "Baseline > Stock")
        assert row["multi_countries"] == "WTR"                       # this BU's countries only
        assert row["BrowserStack Link"].endswith("?q=C1")

    def test_the_download_says_how_to_find_the_rows_in_browserstack(self, project):
        import io
        project(self.CASES)
        ev = bl._tile_evidence("Watsons Turkey", "next_gen")
        book = ng.pd.read_excel(io.BytesIO(
            bl._csv_writer(ev, "automated", "Watsons Turkey", "next_gen")()), sheet_name=None)
        assert list(book) == ["Rows", "BrowserStack filters"]
        recipe = dict(zip(book["BrowserStack filters"]["Field"],
                          book["BrowserStack filters"]["Filter"]))
        assert recipe["EXPECTED"] == "1 rows over 1 cases"
        assert "Automated UAT" in recipe["Automation Status (the custom field)"]

    def test_the_pivot_offers_no_choice_when_there_is_one_way_to_cut(self, monkeypatch):
        seen = []
        monkeypatch.setattr(bl, "st", types.SimpleNamespace(
            dataframe=lambda pv, **k: seen.append(pv), error=pytest.fail))
        monkeypatch.setattr(bl, "section_title", lambda *a, **k: None)
        rows = ng.baseline_rows(self.CASES).drop(columns="bu")          # as a BU's window has it
        bl._baseline_pivot(rows, "k")
        assert "Total" in seen[0].index and "Automated" in seen[0].columns

    def test_the_areas_count_the_same_rows(self, project):
        project([_case("C1", applies=["WTR"], covered=["WTR"]),
                 ng.parse({**_raw("C2", applies=["WTR"], status="Blocked"), "folder_id": 8})],
                {7: "[eLab] Baseline > Stock", 8: "[eLab] Baseline > Forms"})
        rows, cases = ng.rows_by_bu()["Watsons Turkey"], ng.area_frame("Watsons Turkey")
        expanded = rows.merge(cases[["case_id", "section_path"]], on="case_id")
        auto = expanded[expanded["category"] == "automated"]
        table, chain = coverage_tab._coverage_table(cases, auto, set(auto["case_id"]),
                                                    expanded=expanded)
        assert chain == []                                # the service is the first level
        got = table.set_index("section")
        assert got["total"].to_dict() == {"Stock": 1, "Forms": 1}
        assert got["coverage_pct"].to_dict() == {"Stock": 100.0, "Forms": 0.0}
        assert got.loc["Stock", "section_url"].endswith("/folder/7/test-cases")

    def test_the_static_export_reads_it_too(self, project):
        from src import static_export as se
        project(self.CASES)
        entry = se._run_entry(bl.RUN_BIG, "next_gen")
        stats = dict(zip(se.FIELDS, entry["total"]))
        assert (stats["total"], stats["automated"]) == (6, 2)
        assert [r["bu"] for r in entry["rows"]] == ["Kruidvat", "Superdrug", "Watsons Turkey"]


# ── by service ───────────────────────────────────────────────────────────────
ROOT = "[eLab] Baseline > "
LOCATOR = ROOT + "NextGen Store Locator "


class TestServices:
    """BrowserStack has no service field: the folder says it, in the plan's names."""
    PATHS = {1: LOCATOR + "API tests", 2: LOCATOR + "API tests > Nextgen Store Locator MVP2",
             3: ROOT + "NextGen Akamai Waiting room > API tests", 4: ROOT + "NextGen Importer"}

    def _cases(self):
        def at(folder, ident, **kw):
            return ng.parse({**_raw(ident, **kw), "folder_id": folder})
        return [at(1, "C1", applies=["WTR", "LV"], covered=["WTR"]),
                at(1, "C2", applies=["WTR"], status="Blocked"),
                at(2, "C3", applies=["WTR", "SD"], covered=[]),
                at(3, "C4", applies=["SD", "SV"], covered=["SD", "SV"]),
                at(4, "C5", applies=["WTR"], status="Automation not applicable")]

    @pytest.mark.parametrize("path, service", [
        (LOCATOR + "API tests", "Store Service MVP1"),
        (LOCATOR + "API tests > NextGen Store Locator Error handling", "Store Service MVP1"),
        (LOCATOR + "API tests > Nextgen Store Locator MVP2", "Store Service MVP2"),
        (LOCATOR + "Storefront tests > Nextgen Store Locator MVP2 (PolyglotPersistence)",
         "Store Service MVP2"),
        (LOCATOR + "Storefront tests > [NextGen] Store Locator Redesign - MVP2",
         "Store Service Redesign"),
        (LOCATOR + "Storefront tests > NextGen Store Locator Unified Backoffice",
         "Unified Backoffice"),
        (ROOT + "Forms-management > NextGen Form Management", "Form Management"),
        (ROOT + "Forms-management > Form builder UI", "Form Builder"),
        (ROOT + "NextGenification > addressLookup", "Address Lookup"),
        (ROOT + "NextGenification > CapAddress suggestion service on AKS",
         "CapAddress suggestion service on AKS"),
        (ROOT + "Product Information Management > Stores Management",
         "Product Information Management"),
        (ROOT + "Something New > API", "Something New"),
        ("[eLab] Baseline", ng.NO_SERVICE), ("", ng.NO_SERVICE)])
    def test_the_folder_says_the_service(self, path, service):
        assert ng.service_of(path) == service

    def test_the_two_tables_are_the_same_rows(self, project):
        project(self._cases(), self.PATHS)
        by_bu, by_service = bl._nextgen_data(), bl._nextgen_data(by_service=True)
        for col in ("Total", "Automated", "Partially Automated", "Backlog", "Not Applicable"):
            assert by_bu[0][col].sum() == by_service[0][col].sum(), col
        got = by_service[0].set_index("BU")
        assert got["Total"].to_dict() == {"Store Service MVP1": 3, "Store Service MVP2": 2,
                                          "Waiting Room": 2, "Importer": 1}
        assert got["Automated"].to_dict() == {"Store Service MVP1": 1, "Store Service MVP2": 0,
                                              "Waiting Room": 2, "Importer": 0}

    def test_a_case_in_an_unknown_folder_is_still_counted(self, project):
        project([_case("C1", applies=["WTR"])], {99: "elsewhere"})
        assert list(ng.rows_by_service()) == [ng.NO_SERVICE]

    def test_a_service_downloads_its_rows_with_their_business_unit(self, project):
        project(self._cases(), self.PATHS)
        ev = bl._tile_evidence("Waiting Room", "next_gen")
        assert ev["Business Unit"].tolist() == ["Savers", "Superdrug"]
        assert ev[ng.F_COVERED].tolist() == ["SV", "SD"]                # each row its own
        recipe = bl._nextgen_recipe("Waiting Room", "automated", 2, 1)
        assert dict(zip(recipe["Field"], recipe["Filter"]))["Folder"] == self.PATHS[3]

    def test_the_areas_start_from_the_service(self, project):
        project(self._cases(), self.PATHS)
        areas = dict(zip(ng.area_frame("Watsons Turkey")["case_id"],
                         ng.area_frame("Watsons Turkey")["section_path"]))
        assert areas == {"C1": "Store Service MVP1", "C2": "Store Service MVP1",
                         "C3": "Store Service MVP2", "C5": "Importer"}

    def test_automated_without_a_country_is_said(self, project):
        """A service finished everywhere reads 0% when its cases do not say where:
        the page has to say why (Waiting Room and Store Service MVP2, 2026-12-22)."""
        project(self._cases(), self.PATHS)
        frames = bl._nextgen_data(by_service=True)[1]
        assert ng.unplaced(frames[("Store Service MVP2", "next_gen")]) == (2, 1)
        assert "2 of the Partially rows are 1 case whose" in bl._unplaced_note(frames)
        assert bl._unplaced_note({1: frames[("Waiting Room", "next_gen")]}) == ""

    def test_nothing_to_automate_is_not_a_red_zero(self, project):
        project(self._cases(), self.PATHS)
        table = bl._summary_table_html(bl._nextgen_data(by_service=True)[0],
                                       ["Total", "Automated", "Not Applicable"], by="Service")
        row = table[table.index("Importer"):]
        assert "Nothing to automate" in row and "0.0%" not in row
        assert '<th class="l">Service</th>' in table

    def test_a_link_to_a_service_opens_the_services(self, monkeypatch):
        monkeypatch.setattr(gf.nextgen_bs, "configured", lambda: True)
        st.session_state.clear()
        monkeypatch.setattr(gf.st, "query_params", {"scope": "next_gen", "bu": "Shopping List"})
        gf._seed_from_url()
        assert gf.current() == ("next_gen", "Shopping List")
        monkeypatch.setattr(bl.choice, "pick", lambda _l, _o, key, **k: st.session_state[key])
        assert bl._row_picker("next_gen") == bl.BY_SERVICE
        assert bl._row_picker("website") == bl.BY_BU
        st.session_state.clear()

    def test_the_static_export_has_both_tables(self, project):
        from src import static_export as se
        project(self._cases(), self.PATHS)
        bus, services = (se._run_entry(bl.RUN_BIG, "next_gen", by)
                         for by in (bl.BY_BU, bl.BY_SERVICE))
        assert bus["total"] == services["total"]
        room = next(r for r in services["rows"] if r["bu"] == "Waiting Room")
        assert [c[0] for c in room["countries"]] == ["Savers", "Superdrug"]


# ── the section ──────────────────────────────────────────────────────────────
class TestScope:
    def setup_method(self):
        st.session_state.clear()

    def teardown_method(self):
        st.session_state.clear()

    def test_it_is_offered_only_once_both_keys_are_in_the_secrets(self, monkeypatch):
        have: dict[str, str] = {}
        monkeypatch.setattr(gf.nextgen_bs, "_all_secrets", lambda: have)
        assert "next_gen" not in gf.scopes_available()
        have["BROWSERSTACK_USERNAME"] = "someone"
        assert "next_gen" not in gf.scopes_available()
        have["BROWSERSTACK_ACCESS_KEY"] = "key"
        assert "next_gen" in gf.scopes_available()

    def test_testrail_has_no_part_in_it_any_more(self):
        from src import bu_rules
        assert {r.scope for r in bu_rules.ALL_RULES} == {"website", "mobile_app"}
        assert 9570 not in {r.suite_id for r in bu_rules.ALL_RULES}
        assert gf.scope_label("next_gen") == "🧩 Next Gen"

    def test_its_bus_come_in_the_dashboards_order(self, monkeypatch):
        monkeypatch.setattr(gf.nextgen_bs, "configured", lambda: True)
        assert gf.bus_for_scope("next_gen") == [b for b in gf._BU_ORDER if b in ng.KNOWN_BUS]

    def test_it_does_not_wait_for_testrail(self):
        """Opened first in the morning, it used to sit through the whole TestRail load."""
        import pathlib

        from src import freshness
        assert set(freshness.OWN_SOURCE) == {"next_gen", "martech"}
        assert "cold = not_loaded and scope not in freshness.OWN_SOURCE" in pathlib.Path(
            "app.py").read_text(encoding="utf-8")

    def test_the_overview_is_not_offered_where_it_has_nothing_to_count(self):
        from src.ui import overview_tab
        assert [overview_tab.applies_to(s) for s in ("website", "mobile_app", "next_gen",
                                                     "martech")] == [True, True, False, False]


def _draw(cases=(), *, fails=""):
    """The Backlog tab under Next Gen, reading *cases* — or failing to."""
    def app(cases, fails):
        from src import nextgen_bs as ng
        from src.ui import backlog_tab as bl

        def load():
            if fails:
                raise ng.BrowserStackError(fails)
            return cases, 1.0
        saved = (ng.load, bl.global_filter.current)
        ng.load, bl.global_filter.current = load, lambda: ("next_gen", "Drogas")
        ng.rows_by_bu.clear()
        try:
            bl.render()
            if not fails:
                bl.render_detail(popup=True)
        finally:
            ng.load, bl.global_filter.current = saved
            ng.rows_by_bu.clear()
    return AppTest.from_function(app, args=(list(cases), fails), default_timeout=30).run()


class TestPage:
    def test_the_table_and_a_window_are_drawn(self):
        at = _draw([_case("C1", applies=["WTR", "LV"], covered=["WTR"]),
                    _case("TC-2", status=None, tags=())])
        assert not at.exception, at.exception
        assert not at.warning                                   # no "do not quote" any more
        drawn = " ".join(m.value for m in at.markdown)
        assert "Watsons Turkey" in drawn and "Drogas" in drawn and "All Business Units" in drawn
        assert "class='panel'" in drawn                         # Drogas' window
        assert [r.options for r in at.radio] == [["By Business Unit", "By Service"]]

    def test_a_failure_shows_an_error_and_no_figure(self):
        at = _draw(fails="HTTP 500")
        assert not at.exception, at.exception
        assert "HTTP 500" in at.error[0].value
        assert "bl-summary" not in " ".join(m.value for m in at.markdown)
