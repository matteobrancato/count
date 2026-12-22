"""Next Gen, counted from test plan TP-132 in BrowserStack.

What is tested is what would make it dangerous: that it can only READ, that a reply
it does not understand is an error and never a table of zeros or a smaller total, that
what is not counted is named, that a plan its cases contradict is said to be, and that
its figures go through the Backlog's own table, window and downloads instead of a second
version of them."""
from __future__ import annotations

import inspect
import re
import types

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from src import nextgen_bs as ng
from src.ui import backlog_tab as bl
from src.ui import coverage_tab, data_quality
from src.ui import global_filter as gf


def _raw(ident="C1", *, status="Automated", type_="API", prio="High",
         tags=("big_regr_desktop",), applies=(), folder=7, **fields):
    """A test case as the documented API returns it."""
    cf = [{"name": "Automation Status", "value": status},
          {"name": "multi_countries", "value": list(applies)}]
    cf += [{"name": k.replace("_", " "), "value": v} for k, v in fields.items()]
    return {"identifier": ident, "title": f"Title {ident}", "folder_id": folder, "case_type": type_,
            "priority": prio, "tags": list(tags), "custom_fields": cf, "steps": ["heavy"]}


def _case(*args, **kw) -> ng.Case:
    return ng.parse(_raw(*args, **kw))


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


# ── a plan ───────────────────────────────────────────────────────────────────
# Its sub-plans, in the plan's own spelling.
PLANS = {"STP-435": "AQA: Store service MVP1", "STP-437": "AQA: Store Service MVP2",
         "STP-434": "AQA: Address lookup", "STP-436": "AQA: Shopping List",
         "STP-438": "AQA: Waiting Room", "STP-431": "AQA: Form management",
         "STP-433": "AQA: CIAM", "STP-432": "AQA: Form Builder", "STP-439": "AQA: Importer",
         "STP-440": "AQA: Store Service Redesign MVP 2",
         "STP-441": "AQA: [Draft] CMS Regression run",
         "STP-442": "NextGen Automation Backlog [Reference Backlog for the reports]",
         "STP-500": "AQA: Loyalty"}


def _plan(*runs) -> dict:
    """What `_fetch_plan` keeps, from (sub-plan, what the run's name adds, {case:
    result}); each case is in folder 7 unless written "C1@8"."""
    out = {"plans": dict(PLANS), "runs": {}, "tests": [], "read_at": 1_797_840_000.0}
    for n, (plan, tail, results) in enumerate(runs, 1):
        run = f"TR-{n}"
        out["runs"][run] = (f"{PLANS[plan]} {tail}".strip(), f"{ng.BASE_URL}/projects/1/{n}")
        for case, result in results.items():
            ident, _, folder = case.partition("@")
            out["tests"].append({"plan": plan, "run": run, "case_id": ident,
                                 "title": f"Title {ident}", "result": result, "type": "api",
                                 "priority": "High", "folder_id": int(folder or 7)})
    return out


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
    caches = (ng._fetch_raw, ng._fetch_folders, ng._fetch_plan)
    for cache in caches:
        cache.clear()
    yield types.SimpleNamespace(asked=asked, answers=answers)
    for cache in caches:
        cache.clear()


@pytest.fixture
def project(monkeypatch):
    """Next Gen made of the given plan, its cases, and the folders they are in."""
    def install(plan, cases=(), paths=None):
        monkeypatch.setattr(ng, "_fetch_plan", lambda: plan)
        monkeypatch.setattr(ng, "load", lambda: (list(cases), 1_797_840_000.0))
        monkeypatch.setattr(ng, "folder_paths", lambda: paths or {7: "Baseline > Stock"})
        monkeypatch.setattr(ng, "configured", lambda: True)
        bl._build_tile_evidence.clear()
        data_quality._scan.clear()
    yield install
    for cache in (bl._build_tile_evidence, data_quality._scan):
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
        api.answers += [_page([_raw("C1", applies=["WTR"]), _raw("C2")],
                              count=3, nxt=2),
                        _page([_raw("C2"), _raw("C3")], count=3)]
        cases, read_at = ng.load()
        assert [c.ident for c in cases] == ["C1", "C2", "C3"] and read_at > 0
        assert [kw["params"]["p"] for _u, kw in api.asked] == [1, 2]
        assert api.asked[0][0].endswith("/api/v2/projects/PR-182/test-cases")

    def test_a_partial_list_is_an_error(self, api):
        api.answers.append(_page([_raw("C1", applies=["WTR"])], count=2587))
        with pytest.raises(ng.BrowserStackError, match="Only 1 of the 2,587"):
            ng.load()

    def test_a_rate_limit_is_waited_out(self, api):
        api.answers += [_Resp(status=429, headers={"Retry-After": "2"}),
                        _page([_raw("C1", applies=["WTR"])])]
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
        ({"tags": ()}, "big_regr"),
    ])
    def test_a_reply_without_a_counted_field_is_refused(self, api, broken, said):
        api.answers.append(_page([_raw(**{"applies": ["WTR"], **broken})]))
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
        assert _case(applies=["TPS UK", "IPXL NL"]).applies == _case(
            applies=["TPSUK", "IPXL  nl"]).applies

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


# ── reading the plan ─────────────────────────────────────────────────────────
class _Server:
    """BrowserStack's answers about a plan, by path; the runs are read in parallel, so
    they cannot be a list of answers in order."""

    def __init__(self, plan, *, page=300):
        self.plan, self.page, self.asked, self.counts = plan, page, [], {}

    def get(self, url, params=None, **_kw):
        self.asked.append(url)
        tail = url.split("/projects/PR-182/")[1]
        p, key = self.plan, tail.rsplit("/", 1)[1]
        if tail == "test-plans/TP-132/sub-test-plans":
            key, items = "sub_test_plans", [{"identifier": i, "name": n}
                                            for i, n in p["plans"].items()]
        elif tail.startswith("test-plans/"):
            key, mine = "test_runs", tail.split("/")[1]
            ids = list(dict.fromkeys(t["run"] for t in p["tests"] if t["plan"] == mine))
            items = [{"identifier": r, "name": p["runs"][r][0],
                      "urls": {"self": p["runs"][r][1]}} for r in ids]
        else:
            key, mine = "test_cases", tail.split("/")[1]
            items = [{"identifier": t["case_id"], "name": t["title"], "case_type": t["type"],
                      "priority": t["priority"], "latest_status": t["result"],
                      "folder_path": [1, t["folder_id"]]}
                     for t in p["tests"] if t["run"] == mine]
        n = (params or {}).get("p") or 1
        shown = items[(n - 1) * self.page:n * self.page]
        return _Resp({"success": True, key: shown, "info": {
            "count": self.counts.get(tail, len(items)),
            "next": n + 1 if n * self.page < len(items) else None}})


@pytest.fixture
def server(api, monkeypatch):
    def install(plan, **kw):
        made = _Server(plan, **kw)
        monkeypatch.setattr(ng.requests, "get", made.get)
        ng._fetch_plan.clear()
        return made
    return install


class TestReadingThePlan:
    def test_every_run_of_every_sub_plan_is_read(self, server):
        plan = _plan(("STP-436", "DRG", {"C1": "passed", "C2": "untested", "C3": "blocked"}),
                     ("STP-436", "WTR", {"C1": "Passed (stubbed)"}),
                     ("STP-433", "", {"C9": "passed"}))
        server(plan, page=2)
        got = ng._fetch_plan()
        assert {k: got[k] for k in ("plans", "runs")} == {k: plan[k] for k in ("plans", "runs")}
        assert sorted(got["tests"], key=str) == sorted(plan["tests"], key=str)

    def test_a_run_read_in_part_is_an_error(self, server):
        made = server(_plan(("STP-436", "DRG", {"C1": "passed", "C2": "untested"})))
        made.counts["test-runs/TR-1/test-cases"] = 45
        with pytest.raises(ng.BrowserStackError, match="Only 2 of the 45"):
            ng._fetch_plan()

    def test_results_renamed_are_an_error_not_a_zero(self, server):
        server(_plan(("STP-436", "DRG", {"C1": "8992766"})))    # an option's id, not its name
        with pytest.raises(ng.BrowserStackError, match="No test of plan TP-132 has passed"):
            ng._fetch_plan()

    def test_only_browserstacks_own_address_is_a_link(self):
        ours = f"{ng.BASE_URL}/projects/4381624/test-runs/86887449"
        assert ng._address({"urls": {"self": ours}}) == ours
        assert ng._address({"urls": {"self": "https://elsewhere.example/projects/1"}}) == ""
        assert ng._address({}) == ""


# ── the figures ──────────────────────────────────────────────────────────────
# The plan of 2026-12-22, whose totals were checked by hand against BrowserStack's own
# charts: (sub-plan, run, automated, still to do, Not Applicable).  How Form Management's
# last two columns split between its runs, and that of the runs of no Business Unit here between theirs, is made up.
READ = [("STP-435", "DRG", 46, 0, 25), ("STP-435", "IPXL BE", 49, 0, 22),
        ("STP-435", "XYZ FR", 362, 1, 0),
        ("STP-437", "WTR", 14, 0, 0), ("STP-437", "IPXL", 14, 0, 0), ("STP-437", "DRG", 12, 2, 0),
        ("STP-437", "XYZ CZ", 98, 0, 0),
        ("STP-434", "WTR", 14, 0, 0), ("STP-434", "SV", 14, 0, 0), ("STP-434", "SD", 14, 0, 0),
        ("STP-436", "DRG", 41, 0, 11), ("STP-436", "WTR", 41, 0, 11),
        ("STP-436", "IPXL", 39, 0, 13), ("STP-436", "TPS", 38, 0, 14),
        ("STP-438", "", 10, 0, 0),
        ("STP-431", "WTR", 52, 4, 17), ("STP-431", "TP", 55, 4, 14), ("STP-431", "TPS", 52, 4, 17),
        ("STP-431", "KV", 56, 4, 13), ("STP-431", "DRG", 53, 5, 15), ("STP-431", "IPXL", 57, 4, 12),
        ("STP-440", "MVP2 DRG", 14, 0, 20), ("STP-440", "MVP2 WTR", 14, 0, 20),
        ("STP-432", "IPXL", 2, 39, 25), ("STP-433", "", 0, 21, 0),
        ("STP-439", "DRG", 0, 0, 4), ("STP-439", "WTR", 0, 0, 4), ("STP-439", "TPS", 0, 0, 4),
        ("STP-441", "", 0, 0, 89), ("STP-442", "", 10, 227, 1)]


def _as_read() -> dict:
    """Every service has cases of its own, but for the 65 the reference backlog shares."""
    def case(plan, i):
        shared = plan == "STP-442" and i < 65
        return f"C{('STP-435' if shared else plan)[4:]}{i:03d}"
    plan = _plan(*((plan, tail, {case(plan, i): "passed" if i < done else
                                 "untested" if i < done + todo else "Not Applicable"
                                 for i in range(done + todo + na)})
                   for plan, tail, done, todo, na in READ))
    for run, (name, url) in plan["runs"].items():        # as it is written there
        plan["runs"][run] = (name.replace("Redesign MVP 2 MVP2", "Redesign MVP2"), url)
    return plan


class TestTheRule:
    @pytest.mark.parametrize("result, category", [
        ("passed", "automated"), ("Passed (stubbed)", "automated"),
        ("Passed with issue", "automated"), ("passed_with_issue", "automated"),
        ("Not Applicable", "not_applicable"), ("not_applicable", "not_applicable"),
        ("untested", "backlog"), ("blocked", "backlog"), ("No-Run", "backlog"),
        ("failed", "backlog"), ("in_progress", "backlog"), ("Something new", "backlog"),
        ("", "backlog"), (None, "backlog")])
    def test_the_result_decides(self, result, category):
        assert ng.category_of(result) == category

    @pytest.mark.parametrize("run, plan, bu", [
        ("AQA: Shopping List DRG", "AQA: Shopping List", "Drogas"),
        ("AQA: Store service MVP1 IPXL BE", "AQA: Store service MVP1", "ICI Paris XL"),
        ("aqa:  store Service mvp2 WTR", "AQA: Store Service MVP2", "Watsons Turkey"),
        ("AQA: Form management TP", "AQA: Form management", "Trekpleister"),
        ("AQA: Form management TPS", "AQA: Form management", "The Perfume Shop"),
        ("AQA: Waiting Room", "AQA: Waiting Room", ng.NO_BU),
        ("AQA: Store Service Redesign MVP2 DRG", "AQA: Store Service Redesign MVP 2", "Drogas"),
        ("AQA: " + PLANS["STP-442"], PLANS["STP-442"], ng.NO_BU),
        ("AQA: Shopping List XYZ", "AQA: Shopping List", ""),
        ("AQA: Another name DRG", "AQA: Shopping List", "")])
    def test_the_run_says_the_business_unit(self, run, plan, bu):
        """One it does not recognise is of none, never of the wrong one."""
        assert ng.bu_of_run(run, plan) == bu

    def test_the_bus_are_the_dashboards_own(self):
        assert set(ng.KNOWN_BUS) == set(ng._BU_OF_TOKEN.values()) <= set(gf._BU_ORDER)

    def test_it_gives_the_figures_counted_by_hand(self, project):
        project(_as_read())
        by_service = bl._nextgen_data(by_service=True)[0].set_index("BU")
        cols = ["Total", "Automated", "Backlog", "Not Applicable"]
        assert {k: tuple(v) for k, v in by_service[cols].T.items()} == {
            "Store Service MVP1": (142, 95, 0, 47), "Store Service MVP2": (42, 40, 2, 0),
            "Store Service Redesign": (68, 28, 0, 40),
            "Address Lookup": (42, 42, 0, 0), "Shopping List": (208, 159, 0, 49),
            "Waiting Room": (10, 10, 0, 0), "Form Management": (438, 325, 25, 88),
            "Form Builder": (66, 2, 39, 25), "CIAM": (21, 0, 21, 0), "Importer": (12, 0, 0, 12),
            "CMS (draft)": (89, 0, 0, 89),
            "Reference Backlog": (173, 0, 172, 1)}      # 238 in the plan, 65 in a service too
        by_bu = bl._nextgen_data()[0]
        for table in (by_service, by_bu):
            assert tuple(table[cols].sum()) == (1311, 701, 259, 351)
        assert by_bu["BU"].tolist() == [
            b for b in gf.bus_for_scope("next_gen") if b != "Watsons Ukraine"]


class TestNothingIsLeftOutInSilence:
    def test_what_the_plan_holds_and_is_not_counted_is_named(self, project):
        project(_as_read())
        assert ng.not_counted() == (461, 2)
        assert ("In TP-132 but not counted here: 461 tests in 2 runs of no Business Unit on "
                "this dashboard.") in bl._nextgen_notes()

    def test_a_test_of_the_reference_that_a_service_has_is_counted_once(self, project):
        """The reference backlog repeats cases that are in the run of a service, most of
        them still open there and done here: the service's result is the one that counts
        (Matteo, 2026-12-22)."""
        project(_plan(("STP-442", "", {"C1": "No-Run", "C2": "passed", "C3": "No-Run",
                                       "C4": "No-Run", "C5": "No-Run"}),
                      ("STP-436", "DRG", {"C1": "passed", "C2": "passed", "C4": "blocked"}),
                      ("STP-436", "WTR", {"C1": "blocked"}),
                      ("STP-436", "XYZ", {"C3": "passed"})))       # of no BU here
        assert sorted(ng.repeated()["case_id"]) == ["C1", "C2", "C4"]
        ours = ng.counted()
        assert ours[ours["service"] == ng.REFERENCE]["case_id"].tolist() == ["C3", "C5"]
        assert ours[ours["case_id"] == "C1"]["category"].tolist() == ["automated", "backlog"]
        note = ("3 tests of the Reference Backlog are also in the run of a service: counted "
                "once, there, with the service's result.")
        assert note in bl._nextgen_notes()
        assert bl._repeated_note(ng.REFERENCE) == bl._repeated_note(ng.NO_BU) == note
        assert bl._repeated_note("Drogas") == bl._repeated_note("Shopping List") == ""

    def test_a_reference_wholly_in_the_services_has_not_left_the_plan(self, project):
        plan = _as_read()
        plan["tests"] = [t for t in plan["tests"] if t["plan"] != "STP-442" or
                         t["case_id"].startswith("C435")]
        project(plan)
        assert ng.REFERENCE not in ng.rows_by_service() and ng.without_tests() == []
        assert len(ng.repeated()) == 65

    def test_a_new_service_is_a_row_of_its_own(self, project):
        project(_plan(("STP-500", "DRG", {"C1": "passed"}), ("STP-436", "DRG", {"C2": "passed"})))
        assert list(ng.rows_by_service()) == ["Shopping List", "Loyalty"]
        assert ng.is_service("Loyalty") and not ng.is_service("Drogas")
        assert not ng.is_service(ng.NO_BU) and not ng.is_service("")

    def test_a_service_that_left_the_plan_is_named(self, project):
        plan = _as_read()
        project(plan)
        assert ng.without_tests() == []
        plan["tests"] = [t for t in plan["tests"] if t["plan"] != "STP-438"]
        project(plan)
        assert "No test in TP-132 any more, so in no total: Waiting Room." in bl._nextgen_notes()

    def test_every_test_is_counted_or_named(self, project):
        plan = _as_read()
        project(plan)
        assert (len(ng.counted()) + len(ng.repeated()) + ng.not_counted()[0]
                == len(plan["tests"]) == 1837)

    def test_a_result_nobody_has_explained_is_named(self, project):
        project(_plan(("STP-436", "DRG", {"C1": "Signed off", "C2": "blocked"})))
        assert ng.new_results() == ["Signed off"]
        assert "with the result Signed off." in " ".join(bl._nextgen_notes())

    def _contradicted(self, project):
        project(_plan(("STP-436", "DRG", {"C1": "passed", "C2": "untested", "C3": "passed",
                                          "C4": "Not Applicable"}),
                      ("STP-436", "WTR", {"C1": "Passed with issue"})),
                [_case("C1", status="Not automated"), _case("C2"), _case("C3"),
                 _case("C4", status="Not automated"),
                 _case("C5", status="Not automated"),               # the plan leaves it out
                 _case("C6", status="Automation not applicable"),   # nothing to automate
                 _case("C7", tags=()), _case("C8", applies=["XYZ"]), _case("C9", folder=9)],
                {7: "Baseline > NextGen Shopping List", 9: "Baseline > Elsewhere"})

    def test_a_case_that_contradicts_the_plan_is_listed(self, project):
        self._contradicted(project)
        found = data_quality._scan("next_gen")["ng_disagree"]
        assert found[["case", "result in the plan", "status of the case", "runs"]].values.tolist() \
            == [["C1", "Passed with issue", "Not automated", "Watsons Turkey"],
                ["C1", "passed", "Not automated", "Drogas"],
                ["C2", "untested", "Automated", "Drogas"]]
        assert data_quality.finding_count("next_gen") == 3

    def test_the_page_says_how_many_automated_ones_the_case_does_not_back(self, project):
        self._contradicted(project)
        assert bl._unconfirmed_note().startswith("2 tests count as automated because the plan")
        assert bl._unconfirmed_note("Drogas").startswith("1 test counts as automated")
        assert bl._unconfirmed_note("Waiting Room") == ""

    def test_a_regression_case_the_plan_leaves_out_is_listed(self, project):
        self._contradicted(project)
        found = data_quality._scan("next_gen")["ng_outside"]
        assert found[["case", "service"]].values.tolist() == [
            ["C5", "Shopping List"], ["C9", "Elsewhere"]]

    @pytest.mark.parametrize("found", [
        {"elsewhere": pd.DataFrame([{"cases": 5}])},      # nothing of ours to fix
        {"a_check_of_older_code": pd.DataFrame([{"case": "C1"}])}])
    def test_the_panel_opens_with_nothing_to_download(self, monkeypatch, found):
        """"No objects to concatenate", on the page and in the log of 2026-12-22."""
        def panel():
            from src.ui import data_quality
            data_quality.render_body("next_gen")
        monkeypatch.setattr(data_quality, "applies_to", lambda _scope: True)
        monkeypatch.setattr(data_quality, "_scan", lambda _scope: found)
        at = AppTest.from_function(panel, default_timeout=30).run()
        assert not at.exception and not at.get("download_button")
        assert any("Nothing changes a figure" in m.value for m in at.markdown)

    def test_every_finding_has_a_title(self, project):
        self._contradicted(project)
        shown = {k for k, _t, _d in data_quality._AFFECTS_FIGURES + data_quality._HYGIENE}
        assert set(data_quality._scan("next_gen")) <= shown

    def test_without_the_cases_the_figures_stand_and_the_page_says_so(self, project, monkeypatch):
        project(_as_read())

        def down():
            raise ng.BrowserStackError("HTTP 500")
        monkeypatch.setattr(ng, "load", down)
        assert bl._nextgen_data()[0]["Total"].sum() == 1311
        assert "could not be checked" in bl._unconfirmed_note()

    def test_the_link_opens_the_case(self):
        assert ng.case_url(_case("C42")).endswith("/projects/4381624/folder/7/test-cases?q=C42")


# ── one table, one window, one download ──────────────────────────────────────
class TestItGoesThroughTheBacklogs:
    def test_the_summary_has_the_backlogs_columns_and_adds_up(self, project):
        project(_as_read())
        summary, by_bu, _auto = bl._run_data(bl.RUN_BIG, "next_gen")
        assert set(summary["Scope"]) == {"Next Gen"}
        cats = ["Automated", "Backlog", "In Progress", "Partially Automated", "To be Updated",
                "Not Applicable", "Unknown"]
        assert (summary[cats].sum(axis=1) == summary["Total"]).all()
        assert not {"Java", "TestIM", "Playwright"} & set(summary.columns)
        assert set(by_bu) == {(b, "next_gen") for b in summary["BU"]}

    def test_the_total_is_the_rows_not_an_average_of_percentages(self, project):
        project(_as_read())
        _summary, by_bu, _auto = bl._run_data(bl.RUN_BIG, "next_gen")
        total = bl._total_row(by_bu, "next_gen")
        assert (total["Total"], total["Automated"], total["Coverage %"],
                total["Coverage vs Automatable %"]) == (1311, 701, 53.5, 73.0)

    def test_the_total_row_opens_nothing(self, project):
        project(_as_read())
        summary, by_bu, _auto = bl._run_data(bl.RUN_BIG, "next_gen")
        out = bl._summary_table_html(summary, ["Total", "Automated", "Backlog"], clickable=True,
                                     total=bl._total_row(by_bu, "next_gen"))
        last = out[out.rindex("<tr"):]
        assert "class='total'" in last and "All Business Units" in last
        assert "data-bu" not in last and "<button" not in last
        assert out.count("data-bu") == 2 * len(summary)

    def test_a_finished_service_does_not_read_as_work_to_do(self, project):
        """Two thirds automated, one third Not Applicable: nothing is left."""
        project(_as_read())
        table = bl._summary_table_html(bl._nextgen_data(by_service=True)[0],
                                       ["Total", "Automated", "Backlog", "Not Applicable"],
                                       by="Service")
        assert '<th class="l">Service</th>' in table
        row = table[table.index("Store Service MVP1"):table.index("Store Service MVP2")]
        assert "66.9%" in row and "excl. Not Applicable" in row and "100.0%" in row
        row = table[table.index("Waiting Room"):table.index("Form Management")]
        assert "excl. Not Applicable" not in row           # the same figure twice
        row = table[table.index("Importer"):table.index("CMS (draft)")]
        assert "Nothing to automate" in row

    def test_every_tile_downloads_its_own_rows(self, project):
        project(_as_read())
        for by_service, names in ((False, ("Drogas", ng.NO_BU)), (True, ("Form Management",))):
            frames = bl._nextgen_data(by_service=by_service)[1]
            for name in names:
                ev = bl._tile_evidence(name, "next_gen")
                s = bl._stats(frames[(name, "next_gen")], ng.pd.DataFrame())
                for cat, _label in bl._EXPORT_CATEGORIES:
                    assert len(bl._rows_for_category(ev, cat)) == s[cat], (name, cat)

    def test_a_row_says_what_decided_it(self, project):
        project(_plan(("STP-436", "WTR", {"C1": "Passed (stubbed)"})),
                [_case("C1", status="Not automated")])
        ev = bl._tile_evidence("Watsons Turkey", "next_gen")
        row = ev.iloc[0]
        assert len(ev) == 1 and row["Category"] == "Automated"
        assert (row["Business Unit"], row["Service"], row["Result in the plan"], row["Run name"],
                row["Automation Status of the case"], row["Area"]) == (
            "Watsons Turkey", "Shopping List", "Passed (stubbed)", "AQA: Shopping List WTR",
            "Not automated", "Baseline > Stock")
        assert row["BrowserStack Link"] == f"{ng.BASE_URL}/projects/1/1"

    def test_the_download_says_how_to_find_the_rows_in_browserstack(self, project):
        import io
        project(_as_read())
        ev = bl._tile_evidence("Drogas", "next_gen")
        book = ng.pd.read_excel(io.BytesIO(
            bl._csv_writer(ev, "automated", "Drogas", "next_gen")()), sheet_name=None)
        assert list(book) == ["Rows", "In BrowserStack"]
        recipe = dict(zip(book["In BrowserStack"]["Field"], book["In BrowserStack"]["Filter"]))
        assert recipe["EXPECTED"].startswith(f"{46 + 12 + 41 + 53 + 14} tests over")
        assert recipe["Test plan"] == "TP-132"
        assert sum(str(k).startswith("Run TR-") for k in recipe) == 6
        assert recipe["Result of the test in the run"].startswith("Passed, Passed (stubbed)")

    def test_the_download_names_the_tests_the_run_shows_and_the_page_does_not(self, project):
        project(_as_read())
        said = {cat: dict(bl._nextgen_recipe(ng.REFERENCE, cat, 1, 1).values.tolist()).get(
            "Shown there and not counted here", "") for cat in ("backlog", "automated",
                                                                "not_applicable", "total")}
        assert said["backlog"].startswith("55 of the Reference Backlog, counted in the run")
        assert said["automated"].startswith("10 of") and said["total"].startswith("65 of")
        assert said["not_applicable"] == ""
        assert "Shown there" not in bl._nextgen_recipe("Drogas", "total", 1, 1).to_string()

    def test_the_pivot_cuts_a_bu_by_service_and_a_service_by_bu(self, project, monkeypatch):
        project(_as_read())
        seen = []
        monkeypatch.setattr(bl, "st", types.SimpleNamespace(
            dataframe=lambda pv, **k: seen.append(pv), error=pytest.fail))
        monkeypatch.setattr(bl, "section_title", lambda *a, **k: None)
        bl._baseline_pivot(ng.rows_of("Superdrug"), "k")
        bl._baseline_pivot(ng.rows_of("Address Lookup"), "k")
        assert [pv.index.name for pv in seen] == ["Service", "Business Unit"]
        assert "Total" in seen[0].index and "Automated" in seen[0].columns

    def test_the_areas_count_the_same_rows(self, project):
        project(_plan(("STP-436", "WTR", {"C1": "passed", "C2@8": "untested"}),
                      ("STP-438", "", {"C3@9": "passed"})),
                paths={7: "[eLab] Baseline > Shopping > List > Read",
                       8: "[eLab] Baseline > Shopping > List > Write",
                       9: "[eLab] Baseline > Waiting"})
        rows, cases = ng.rows_of("Watsons Turkey"), ng.area_frame("Watsons Turkey")
        assert cases["section_path"].tolist() == ["Shopping List > Read", "Shopping List > Write"]
        expanded = rows.merge(cases[["case_id", "section_path"]], on="case_id")
        auto = expanded[expanded["category"] == "automated"]
        table, _chain = coverage_tab._coverage_table(cases, auto, set(auto["case_id"]),
                                                     expanded=expanded)
        assert (table["total"].sum(), table["automated"].sum()) == (2, 1)
        assert ng.area_frame("Waiting Room")["section_path"].tolist() == ["Waiting Room"]

    def test_the_static_export_has_both_tables(self, project):
        from src import static_export as se
        project(_as_read())
        bus, services = (se._run_entry(bl.RUN_BIG, "next_gen", by)
                         for by in (bl.BY_BU, bl.BY_SERVICE))
        stats = dict(zip(se.FIELDS, bus["total"]))
        assert bus["total"] == services["total"]
        assert (stats["total"], stats["automated"], stats["backlog"]) == (1311, 701, 259)
        assert (bus["cut"], services["cut"]) == ("Service", "Business Unit")
        assert (bus["bus"], services["bus"]) == (8, 12)          # "Not split by BU" is no BU
        drogas = next(r for r in bus["rows"] if r["bu"] == "Drogas")
        assert [c[0] for c in drogas["countries"]] == [
            "Form Management", "Importer", "Shopping List", "Store Service MVP1",
            "Store Service MVP2", "Store Service Redesign"]


# ── by service ───────────────────────────────────────────────────────────────
ROOT = "[eLab] Baseline > "
LOCATOR = ROOT + "NextGen Store Locator "


class TestServices:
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
    def test_the_folder_says_the_service_of_a_case_outside_the_plan(self, path, service):
        assert ng.service_of(path) == service

    def test_the_folders_use_the_plans_names(self):
        assert {name for _pattern, name in ng._FOLDER_SERVICES} >= set(ng.SERVICE_NAMES) - {
            ng.REFERENCE, "CMS (draft)"}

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
        assert gf.bus_for_scope("next_gen") == [
            b for b in gf._BU_ORDER if b in ng.KNOWN_BUS] + [ng.NO_BU]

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


def _draw(plan=None, *, fails=""):
    """The Backlog tab under Next Gen, reading *plan* — or failing to."""
    def app(plan, fails):
        from src import nextgen_bs as ng
        from src.ui import backlog_tab as bl

        def fetch():
            if fails:
                raise ng.BrowserStackError(fails)
            return plan
        saved = (ng._fetch_plan, ng.load, ng.folder_paths, bl.global_filter.current)
        ng._fetch_plan, ng.load, ng.folder_paths = fetch, lambda: ([], 1.0), lambda: {}
        bl.global_filter.current = lambda: ("next_gen", "Drogas")
        try:
            bl.render()
            if not fails:
                bl.render_detail(popup=True)
        finally:
            ng._fetch_plan, ng.load, ng.folder_paths, bl.global_filter.current = saved
    return AppTest.from_function(app, args=(plan, fails), default_timeout=30).run()


class TestPage:
    def test_the_table_and_a_window_are_drawn(self):
        at = _draw(_as_read())
        assert not at.exception, at.exception
        assert not at.warning                                   # no "do not quote" any more
        drawn = " ".join(m.value for m in at.markdown)
        assert ng.NO_BU in drawn and "Drogas" in drawn and "All Business Units" in drawn
        assert "class='panel'" in drawn                         # Drogas' window
        assert "Partially" not in drawn and "To be Updated" not in drawn
        assert [r.options for r in at.radio] == [["By Business Unit", "By Service"]]
        assert any("not counted here: 461 tests in 2 runs" in c.value for c in at.caption)

    def test_a_window_with_nothing_to_automate_shows_no_coverage(self):
        """Importer's tests are all Not Applicable: the table says "Nothing to automate"
        and its window said 0.0%, 80 points below the target (2026-12-22)."""
        def app(plan):
            from src import nextgen_bs as ng
            from src.ui import backlog_tab as bl
            from src.ui import coverage_tab
            saved = (ng._fetch_plan, ng.load, ng.folder_paths, bl.global_filter.current)
            ng._fetch_plan, ng.load, ng.folder_paths = (
                lambda: plan, lambda: ([], 1.0), lambda: {})
            bl.global_filter.current = lambda: ("next_gen", "Importer")
            try:
                bl.render_detail(popup=True)
                coverage_tab._nextgen_coverage("Importer")
            finally:
                ng._fetch_plan, ng.load, ng.folder_paths, bl.global_filter.current = saved
        at = AppTest.from_function(app, args=(_as_read(),), default_timeout=30).run()
        assert not at.exception, at.exception
        panel = next(m.value for m in at.markdown if "class='panel'" in m.value)
        assert "Nothing to automate" in panel and "0.0%" not in panel.replace("100.0%", "")
        assert [m.value for m in at.metric if m.label == "Coverage"] == ["—"]
        assert "Nothing to automate" in at.info[0].value

    def test_a_failure_shows_an_error_and_no_figure(self):
        at = _draw(fails="HTTP 500")
        assert not at.exception, at.exception
        assert "HTTP 500" in at.error[0].value
        assert "bl-summary" not in " ".join(m.value for m in at.markdown)
