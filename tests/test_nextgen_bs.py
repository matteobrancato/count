"""Next Gen read from BrowserStack: a beta section beside Microservices.

What is tested is what would make it dangerous: that it can only READ, that a
reply it does not understand is an error and never a table of zeros, that no case
is dropped without being listed, and that the section next door is left alone."""
from __future__ import annotations

import inspect
import re
import types

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from src import nextgen_bs as ng
from src.ui import backlog_tab as bl
from src.ui import data_quality, nextgen_bs_tab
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
    return {(r.Case, r.Country): r.Category for r in rows.itertuples()}


class _Resp:
    def __init__(self, payload=None, status=200, headers=None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}
        self.ok = status < 400

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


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
    ng._fetch_raw.clear()
    yield types.SimpleNamespace(asked=asked, answers=answers)
    ng._fetch_raw.clear()


# ── it can only read ─────────────────────────────────────────────────────────
class TestReadOnly:
    def test_the_only_http_call_is_one_get(self):
        src = inspect.getsource(ng) + inspect.getsource(nextgen_bs_tab)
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
            "next_gen": {"Microservices": 0.003}}},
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


# ── the figures ──────────────────────────────────────────────────────────────
class TestSameRuleAsMicroservices:
    def test_only_the_countries_already_covered_count(self):
        rows = ng.same_rule_rows([_case("C1", applies=["WTR", "LV"], covered=["WTR"]),
                                  _case("C2", applies=["WTR"], status="Not automated")])
        assert _cats(rows) == {("C1", "TR"): "Automated"}

    def test_a_type_other_than_api_is_partially_automated(self):
        rows = ng.same_rule_rows([_case(type_="Regression", covered=["WTR"])])
        assert list(rows["Category"]) == ["Partially Automated"]

    def test_lu_counts_on_highest_priority_only(self):
        assert ng.same_rule_rows([_case(covered=["IPXL LU"])]).empty
        assert len(ng.same_rule_rows([_case(covered=["IPXL LU"], prio="Highest")])) == 1

    def test_the_perfume_shop_uk_is_dropped_as_it_is_today(self):
        assert ng.same_rule_rows([_case(covered=["TPSUK"])]).empty

    def test_two_countries_with_one_iso_code_are_one_row(self):
        assert len(ng.same_rule_rows([_case(covered=["SD", "SV"])])) == 1

    def test_deprecated_and_untagged_cases_are_out(self):
        assert ng.same_rule_rows([_case(covered=["WTR"], Deprecated=True),
                                  _case(covered=["WTR"], tags=())]).empty


class TestEveryCountry:
    def test_one_row_per_country_automated_here_or_elsewhere(self):
        rows = ng.every_country_rows([_case(applies=["WTR", "LV"], covered=["WTR"])])
        assert _cats(rows) == {("C1", "WTR"): "Automated", ("C1", "LV"): "Partially Automated"}

    @pytest.mark.parametrize("status, category", [
        ("Not automated", "Backlog"), ("Ready to be automated", "Backlog"), ("Blocked", "Backlog"),
        ("In progress", "In Progress"), ("To be updated", "To be Updated"),
        ("Automation not applicable", "Not Applicable"), (None, "Unknown")])
    def test_the_status_decides_the_rest(self, status, category):
        rows = ng.every_country_rows([_case(applies=["WTR"], status=status)])
        assert list(rows["Category"]) == [category]

    def test_a_country_automated_but_not_ticked_still_counts(self):
        rows = ng.every_country_rows([_case(applies=["LV"], covered=["LV", "LT"])])
        assert _cats(rows) == {("C1", "LV"): "Automated", ("C1", "LT"): "Automated"}

    def test_a_country_of_no_bu_here_is_no_row(self):
        rows = ng.every_country_rows([_case(applies=["KVN", "XYZ"], covered=["XYZ"])])
        assert rows["Country"].tolist() == ["KVN"]

    def test_a_case_of_no_bu_here_is_set_aside_and_never_a_gap(self):
        """It states its countries: it is not a case somebody forgot to fill in."""
        away = _case(applies=["XYZ"], covered=["XYZ"])
        assert ng.elsewhere(away)
        assert not ng.elsewhere(_case(applies=["KVN", "XYZ"]))
        assert not ng.elsewhere(_case(applies=[], covered=[]))       # no country: a gap

    def test_every_row_of_the_table_adds_up(self):
        cases = [_case("C1", applies=["KVN", "WTR", "SD"], covered=["KVN"]),
                 _case("C2", applies=["KVBE", "WTR"], status="Blocked"),
                 _case("C3", applies=["WTR"], status=None)]
        rows = ng.every_country_rows(cases)
        table = ng.summary(rows, order=["Kruidvat", "Watsons Turkey"])
        assert table["BU"].tolist() == ["Kruidvat", "Watsons Turkey", "Superdrug"]
        assert (table[list(ng.CATEGORIES)].sum(axis=1) == table["Total"]).all()
        assert table["Total"].sum() == len(rows) == 6

    def test_coverage_is_automated_over_every_row(self):
        assert ng.coverage({"Automated": 1, "Backlog": 2, "Not Applicable": 1}) == 25.0
        assert ng.coverage({}) == 0.0


class TestNothingIsLeftOutInSilence:
    def test_each_gap_is_listed_under_its_reason(self):
        gaps = ng.to_complete([
            _case("TC-1", status=None, tags=()),
            _case("C2", applies=(), status="Not automated"),
            _case("C3", applies=["WTR"], covered=()),
            ng.parse({**_raw("C4", tags=()), "custom_fields": [
                {"name": "Big No-Regression", "value": True}]})])
        assert [[c.ident for c in found] for found in gaps.values()] == [
            ["TC-1"], ["C2"], ["C3"], ["C4"]]

    def test_a_regression_case_is_either_counted_or_listed(self):
        cases = [_case("C1", applies=["WTR"]), _case("C2", applies=())]
        counted = set(ng.every_country_rows(cases)["Case"])
        listed = {c.ident for found in ng.to_complete(cases).values() for c in found}
        assert counted | listed == {"C1", "C2"}

    def test_the_link_opens_the_case(self):
        assert ng.case_url(_case("C42")).endswith("/projects/4381624/folder/7/test-cases?q=C42")


# ── the section ──────────────────────────────────────────────────────────────
class TestScope:
    def setup_method(self):
        st.session_state.clear()

    def teardown_method(self):
        st.session_state.clear()

    def test_it_is_offered_only_once_both_keys_are_in_the_secrets(self, monkeypatch):
        have: dict[str, str] = {}
        monkeypatch.setattr(gf.nextgen_bs, "_all_secrets", lambda: have)
        assert "next_gen_bs" not in gf.scopes_available()
        have["BROWSERSTACK_USERNAME"] = "someone"
        assert "next_gen_bs" not in gf.scopes_available()
        have["BROWSERSTACK_ACCESS_KEY"] = "key"
        assert "next_gen_bs" in gf.scopes_available()

    def test_microservices_stays_where_it_was(self, monkeypatch):
        monkeypatch.setattr(gf.nextgen_bs, "configured", lambda: True)
        scopes = gf.scopes_available()
        assert scopes[:4] == ["website", "mobile_app", "next_gen", "next_gen_bs"]
        assert gf.scope_label("next_gen") == "🧩 Microservices"

    def test_it_has_no_bu_and_no_testrail_checks(self, monkeypatch):
        monkeypatch.setattr(gf.nextgen_bs, "configured", lambda: True)
        st.session_state["global_scope"] = gf.scope_label("next_gen_bs")
        assert gf.current() == ("next_gen_bs", "")
        assert data_quality.finding_count("next_gen_bs") is None


def _draw(cases=(), *, fails=""):
    """The Backlog tab under the beta scope, reading *cases* — or failing to."""
    def app(cases, fails):
        from src.ui import backlog_tab as bl
        from src.ui import nextgen_bs_tab as tab

        def load():
            if fails:
                raise tab.ng.BrowserStackError(fails)
            return cases, 1.0
        saved = (tab.ng.load, bl.global_filter.current)
        tab.ng.load, bl.global_filter.current = load, lambda: ("next_gen_bs", "")
        try:
            bl.render()
        finally:
            tab.ng.load, bl.global_filter.current = saved
    return AppTest.from_function(app, args=(list(cases), fails)).run()


class TestPage:
    def test_it_is_drawn_and_says_it_is_a_test(self):
        at = _draw([_case("C1", applies=["WTR", "LV"], covered=["WTR"]),
                    _case("TC-2", status=None, tags=())])
        assert not at.exception, at.exception
        assert "do not quote" in at.warning[0].value
        drawn = " ".join(m.value for m in at.markdown)
        assert "Watsons Turkey" in drawn and "Drogas" in drawn
        assert any("without an Automation Status · 1" in e.label for e in at.expander)

    def test_a_failure_shows_an_error_and_no_figure(self):
        at = _draw(fails="HTTP 500")
        assert not at.exception, at.exception
        assert "HTTP 500" in at.error[0].value
        assert "stat-card" not in " ".join(m.value for m in at.markdown)

    def test_a_name_from_browserstack_is_escaped(self):
        rows = ng.every_country_rows([_case(applies=["KVN"])]).assign(BU="<B>X</B>")
        out = nextgen_bs_tab._table_html(ng.summary(rows))
        assert "<B>X</B>" not in out and "&lt;B&gt;" in out

    def test_the_microservices_view_does_not_read_browserstack(self):
        src = inspect.getsource(bl.render)
        assert src.index('if scope == "next_gen_bs"') < src.index("nextgen_bs_tab.render()")
        assert src.count("nextgen_bs_tab") == 1
