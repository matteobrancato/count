"""What the 2026-12-21 audit found, held so that it cannot come back.

Every case here was on the live dashboard with all the tests green: a figure that
contradicted its own colour, tiles that added up to less than their Total, a source
that stopped being updated under a date of today, an answer that was wrong for a day
because a failure had been cached, a pre-build nobody ever read.
"""
from __future__ import annotations

import pathlib
import re

import pandas as pd
import pytest

from src import features, freshness
from src.ui import backlog_tab as bl
from src.ui import coverage_tab as cov
from src.ui.styles import COLORS, coverage_health, health_ink

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _expanded(categories: dict[str, int], device: str = "Desktop") -> pd.DataFrame:
    rows, cid = [], 0
    for cat, n in categories.items():
        for _ in range(n):
            cid += 1
            rows.append({"case_id": cid, "country_label": "TR", "device": device,
                         "category": cat, "_cat_base": cat, "_automated_row": False})
    return pd.DataFrame(rows)


# ── a figure and its colour ──────────────────────────────────────────────────
class TestTheBacklogVerdict:
    def test_it_is_judged_on_the_figure_shown(self):
        """Superdrug: 70 of 2,322 is 3.0146% — "3.0%", in red, under a 3% rule."""
        assert bl._backlog_health(70, 2_322) == (3.0, False)
        assert bl._backlog_health(72, 2_322) == (3.1, True)
        assert bl._backlog_health(0, 0) == (0.0, False)

    def test_the_pill_and_the_table_agree(self):
        for backlog in (0, 60, 70, 72, 500):
            over = bl._backlog_health(backlog, 2_322)[1]
            ink = health_ink(COLORS["danger"] if over else COLORS["success"])
            assert ink in bl._backlog_badge_html(backlog, 2_322)
            assert ink in bl._backlog_pct_html(backlog, 2_322)

    def test_the_legend_explains_both_colours(self):
        legend = re.sub(r"<[^>]+>", " ", bl._legend_html(backlog=True))
        for text in ("Coverage", "≥ 80%", "≥ 60%", "Backlog", "≤ 3% of total"):
            assert text in legend
        assert "Backlog" not in bl._legend_html(backlog=False)


def _contrast(hex_color: str, on: str = "#FFFFFF") -> float:
    def lum(h):
        rgb = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    a, b = sorted((lum(hex_color), lum(on)), reverse=True)
    return (a + 0.05) / (b + 0.05)


class TestTheFiguresCanBeRead:
    @pytest.mark.parametrize("pct", [90.0, 70.0, 40.0])
    def test_a_health_colour_written_as_text_passes_aa(self, pct):
        color = coverage_health(pct)[1]
        assert _contrast(health_ink(color)) >= 4.5
        assert _contrast(health_ink(color), COLORS["canvas"]) >= 4.5

    def test_the_muted_text_passes_too(self):
        assert _contrast(COLORS["muted"], COLORS["canvas"]) >= 4.5

    def test_captions_are_not_faded_again(self):
        from src.ui import styles
        assert '[data-testid="stCaptionContainer"] { opacity: 1 !important; }' in styles._css()


# ── nothing left out ─────────────────────────────────────────────────────────
class TestTheTilesAddUp:
    CATS = {"automated": 5, "backlog": 2, "in_progress": 1, "partially_automated": 1,
            "to_be_updated": 1, "not_applicable": 2, "unknown": 4}

    def test_every_category_has_a_tile_to_go_to(self):
        """Watsons Turkey: Total 1,351, and seven tiles that made 1,347."""
        shown = {c for c, _label in bl._EXPORT_CATEGORIES} - {"total"}
        assert shown == set(self.CATS)
        s = bl._stats(_expanded(self.CATS), pd.DataFrame())
        assert sum(s[c] for c in shown) == s["total"]

    def test_unknown_is_drawn_only_where_it_occurs(self, monkeypatch):
        drawn = self._tiles(monkeypatch, self.CATS)
        assert drawn["Unknown"] == (4, 4)
        assert drawn["Partially"] == (1, 1)                 # the table's word for it
        assert sum(n for label, (n, _u) in drawn.items() if label != "Total") == drawn["Total"][0]
        assert "Unknown" not in self._tiles(monkeypatch, {"automated": 3, "backlog": 1})

    @staticmethod
    def _tiles(monkeypatch, cats) -> dict:
        import contextlib
        import types
        drawn = {}
        col = types.SimpleNamespace(container=lambda **k: contextlib.nullcontext())
        fake = types.SimpleNamespace(
            columns=lambda n: [col] * n, markdown=lambda *a, **k: None,
            divider=lambda: None, download_button=lambda *a, **k: None)
        monkeypatch.setattr(bl, "st", fake)
        monkeypatch.setattr(bl, "_tile_evidence", lambda *a: pd.DataFrame())
        monkeypatch.setattr(bl, "section_title", lambda *a, **k: None)
        monkeypatch.setattr(bl, "_baseline_pivot", lambda *a, **k: None)
        monkeypatch.setattr(bl, "stat_card",
                            lambda c, label, n, u, badge_html="": drawn.update({label: (n, u)}))
        monkeypatch.setattr(bl.automation_save, "_secrets_table", dict)
        key = ("Watsons Turkey", "website")
        bl._detail_view(*key, {key: _expanded(cats)}, {}, run=bl.RUN_BIG)
        return drawn

    def test_no_automation_save_panel_where_no_bu_has_a_coefficient(self, monkeypatch):
        drawn = []
        self._tiles(monkeypatch, {"automated": 1})
        monkeypatch.setattr(bl.st, "markdown", lambda html, **k: drawn.append(html))
        key = ("Kruidvat", "mobile_app")

        def panels(table):
            drawn.clear()
            monkeypatch.setattr(bl.automation_save, "_secrets_table", lambda: table)
            bl._detail_view(*key, {key: _expanded({"automated": 1}, "iOS")}, {}, run=bl.RUN_BIG)
            return drawn[0]
        assert "Automation save" not in panels({"default": 0.005})      # the Website's alone
        assert "No coefficient configured for Kruidvat" in panels({"mobile_app": {"Drogas": 0.1}})

    def test_the_pivot_names_unknown_instead_of_other(self, monkeypatch):
        import types
        seen = []
        col = types.SimpleNamespace(multiselect=lambda label, opts, default, key: default)
        monkeypatch.setattr(bl, "st", types.SimpleNamespace(
            columns=lambda n: [col] * n, dataframe=lambda pv, **k: seen.append(pv),
            caption=lambda *a: None, error=lambda m: pytest.fail(m)))
        monkeypatch.setattr(bl, "section_title", lambda *a, **k: None)
        bl._baseline_pivot(_expanded(self.CATS), "k")
        names = {c[-1] if isinstance(c, tuple) else c for c in seen[0].columns}
        assert "Unknown" in names and "Other" not in names


# ── the source ───────────────────────────────────────────────────────────────
class TestWhatTheDateSays:
    def test_it_is_a_date_not_an_age(self):
        """A screenshot forwarded on Thursday saying "Updated 10h ago" is about
        no moment at all."""
        import datetime as dt
        ts = dt.datetime(2026, 12, 21, 8, 5, tzinfo=dt.timezone.utc).timestamp()
        assert freshness.as_of(ts) == "21 Dec 2026, 09:05 CET"
        summer = dt.datetime(2026, 7, 1, 7, 5, tzinfo=dt.timezone.utc).timestamp()
        assert freshness.as_of(summer) == "1 Jul 2026, 09:05 CEST"

    def test_a_scope_with_its_own_source_shows_its_own_reading(self, monkeypatch):
        monkeypatch.setattr(freshness, "stamp", lambda: 1_000.0)
        monkeypatch.setattr(freshness, "_own_reads", {})
        assert freshness.read_at("website") == freshness.read_at("mobile_app") == 1_000.0
        assert freshness.read_at("martech") is None
        freshness.note_read("martech", 5_000.0)
        assert freshness.read_at("martech") == 5_000.0
        freshness.note_read("martech", None)               # a later read failed
        assert freshness.read_at("martech") is None

    def test_only_what_changes_a_figure_is_counted(self, monkeypatch):
        """6,384 findings on the Website, most of them a copy of the Superdrug suite
        parked under "[to be deleted]" — and among them the 26 worth opening."""
        import types

        from src.ui import data_quality as dq
        rule = types.SimpleNamespace(suite_id=1, bu="Savers", scope="website",
                                     countries_filter=["SV"], status_field_label="S",
                                     country_field_label="multi_countries")

        def case(cid, countries, area, labels=("big_regr_desktop",)):
            return {"case_id": cid, "title": "t", "suite_id": 1, "labels": list(labels),
                    "multi_countries": countries, "section_path": area, "url": ""}
        raw = pd.DataFrame([
            case(1, ["SV"], "SV > Checkout"),
            case(2, [], "SV > Checkout"),                          # in no figure
            case(3, ["SD"], "[to be deleted] > SD"),               # the parked copy
            case(4, ["SV"], "SV > TO BE DELETED"),                 # still counted
            case(5, ["SD"], "SV > Checkout", labels=()),           # nobody's, not regression
        ])
        exp = pd.DataFrame({"case_id": [1, 4, 4], "category": ["unknown", "automated", "backlog"]})
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, pd.DataFrame(), [rule]))
        other = pd.DataFrame({"case_id": [9], "category": ["unknown"]})
        monkeypatch.setattr(bl, "_backlog_data", lambda: (
            None, {("Savers", "website"): exp, ("Savers", "mobile_app"): other}, {}))
        data = dq._scan_testrail.__wrapped__("website")
        assert data["baseline_no_token"]["case_id"].tolist() == [2]
        assert data["orphan_cases"]["case_id"].tolist() == [5]
        assert data["counted_dead"][["bu", "case_id", "rows"]].values.tolist() == [["Savers", 4, 2]]
        assert data["suspicious_areas"]["cases"].sum() == 2
        assert data["unknown_rows"]["bu"].tolist() == ["Savers"]   # not the other scope's
        assert dq._affecting(data) == 1 + 1 + 1                    # case 2, case 4, one Unknown row

    def test_a_field_that_says_automated_without_its_label_is_listed(self):
        """Watsons Turkey's C3265414 read "Automated" in TestRail and Backlog here, and
        nothing on the page said why (2026-12-23)."""
        import types

        from src.ui import data_quality as dq
        rule = types.SimpleNamespace(bu="Watsons Turkey", status_field_label="S",
                                     labels_filter=["playwright"])
        own = types.SimpleNamespace(bu="Savers", status_field_label="S", labels_filter=[])
        case = {"title": "t", "url": "", "status_S": "Automated"}
        raw = pd.DataFrame([
            {**case, "case_id": 1, "labels": ["big_regr_desktop"]},
            {**case, "case_id": 2, "labels": ["Playwright"]},                  # has it
            {**case, "case_id": 3, "labels": []},                              # unknown
            {**case, "case_id": 4, "labels": [], "status_S": "Not automated"},
            {**case, "case_id": 5, "labels": []}])                             # by Testim
        exp = pd.DataFrame({
            "case_id": [1, 1, 2, 3, 4, 5],
            "category": ["backlog", "not_applicable", "backlog", "unknown", "backlog", "automated"]})
        found = dq._automated_without_the_label(raw, [rule, own], {
            "Watsons Turkey": exp, "Savers": exp})          # Savers' rule wants no label
        assert found[["bu", "case_id", "says", "missing_label", "counted_as"]].values.tolist() == [
            ["Watsons Turkey", 1, "Automated", "playwright", "Backlog, Not Applicable"]]

    def test_a_case_for_no_bu_here_is_counted_not_listed_as_a_mistake(self, monkeypatch):
        """Its country is filled in; the dashboard has no Business Unit for it."""
        import types

        from src.ui import data_quality as dq
        rule = types.SimpleNamespace(suite_id=1, bu="Savers", scope="website",
                                     countries_filter=["SV"], status_field_label="S",
                                     country_field_label="multi_countries")
        base = {"title": "t", "suite_id": 1, "labels": ["big_regr_desktop"],
                "section_path": "A", "url": ""}
        raw = pd.DataFrame([{**base, "case_id": 1, "multi_countries": ["XYZ"]},
                            {**base, "case_id": 2, "multi_countries": []},
                            {**base, "case_id": 3, "multi_countries": ["XYZ", "SD"]}])
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, pd.DataFrame(), [rule]))
        monkeypatch.setattr(bl, "_backlog_data", lambda: (None, {}, {}))
        data = dq._scan_testrail.__wrapped__("website")
        assert data["baseline_no_token"]["case_id"].tolist() == [2, 3]
        assert data["elsewhere"]["cases"].tolist() == [1]
        assert dq._affecting(data) == 2

    def test_every_check_is_shown_once(self):
        from src.ui import data_quality as dq
        keys = [k for k, _t, _d in dq._AFFECTS_FIGURES + dq._HYGIENE]
        assert len(keys) == len(set(keys)) == 9

    def test_every_run_downloads_under_its_own_name(self, monkeypatch):
        monkeypatch.setattr(bl.freshness, "stamp", lambda: 1_797_840_000.0)
        names = {bl._table_file_name("website", run) for run in bl.RUNS}
        assert len(names) == len(bl.RUNS)
        assert all(re.search(r"_\d{4}-\d\d-\d\d\.csv$", n) for n in names)


class TestMartechSaysWhatItLeavesOut:
    def test_the_other_runs_are_counted_under_the_table(self, monkeypatch):
        import contextlib
        import types

        from src import martech
        from src.ui import martech_tab as mt
        run = {"id": 1, "name": "KV NL", "passed_count": 3}
        other = {"id": 2, "name": "XYZ", "passed_count": 40}
        plan = {"name": "P", "entries": [{"runs": [run]}, {"runs": [other]}]}
        drawn = []
        box = contextlib.nullcontext()
        monkeypatch.setattr(mt, "st", types.SimpleNamespace(
            spinner=lambda *a: box, columns=lambda *a, **k: [box, box],
            container=lambda **k: box, caption=lambda *a: None,
            markdown=lambda html, **k: drawn.append(html),
            download_button=lambda *a, **k: None))
        monkeypatch.setattr(mt, "section_title", lambda *a, **k: None)
        monkeypatch.setattr(mt.global_filter, "current", lambda: ("martech", ""))
        monkeypatch.setattr(martech, "fetch_plan",
                            lambda: {"plan": plan, "read_at": 1.0, "base_url": "https://x"})
        monkeypatch.setattr(martech, "fetch_statuses", lambda: {1: "Passed"})
        mt.render()
        page = " ".join(drawn)
        assert "3 in scope of 3 tests in 1 run<" in page
        assert "1 more run of the plan (40 tests) is of no Business Unit" in page
        assert "XYZ" not in page


# ── ready means ready ────────────────────────────────────────────────────────
class TestReadiness:
    @pytest.fixture(autouse=True)
    def _fresh(self, monkeypatch):
        monkeypatch.setattr(freshness, "_ready_for", {})
        self.now = [1.0]
        monkeypatch.setattr(freshness, "stamp", lambda: self.now[0])

    def test_one_load_makes_the_page_ready_for_everyone(self):
        assert not freshness.is_ready("website")
        freshness.mark_ready("website")
        assert freshness.is_ready("website")           # no session involved

    def test_new_numbers_send_everyone_back_to_the_loader(self):
        freshness.mark_ready("website")
        self.now[0] = 2.0                              # the rollover, or ↻
        assert not freshness.is_ready("website")

    def test_the_website_loaded_does_not_make_mobile_app_ready(self, monkeypatch):
        """In a process that has just started Mobile App's suites are still to be read:
        for ten minutes the Website's table stood under its name (2026-12-24)."""
        freshness.mark_ready("website")
        assert not freshness.is_ready("mobile_app")
        monkeypatch.setattr(freshness, "_own_reads", {"martech": 1.0})
        assert freshness.is_ready("martech") and not freshness.is_ready("next_gen")

    def test_mobile_app_is_read_in_the_background_after_the_website(self, monkeypatch):
        from src import martech, nextgen_bs, rules_engine
        did = []
        monkeypatch.setattr(rules_engine, "warmup_cache", lambda scope: did.append(scope))
        monkeypatch.setattr(bl, "_tile_evidence", lambda *_a: None)
        for source in (martech, nextgen_bs):
            monkeypatch.setattr(source, "configured", lambda: False)
        freshness.mark_ready("website")
        rules_engine._prebuild_derived()
        rules_engine._prebuild_derived()                       # once is enough
        assert did == ["mobile_app"] and freshness.is_ready("mobile_app")

    def test_numbers_on_their_way_find_the_place_empty(self, monkeypatch):
        """What clears the last table: Streamlit gives a container drawn again the
        content of the one before, unless a block of another type came in between, and
        that one has to survive the queue, which drops what is replaced unsent."""
        import streamlit.testing.v1.local_script_runner as runner
        from streamlit.testing.v1 import AppTest
        sent, parse = [], runner.parse_tree_from_messages
        monkeypatch.setattr(runner, "parse_tree_from_messages",
                            lambda msgs: sent.extend(msgs) or parse(msgs))

        def page():
            from src.ui import isolation
            isolation.clean_area().text("the loader")
        assert AppTest.from_function(page).run().text[0].value == "the loader"
        here = [m for m in sent if m.HasField("delta") and list(m.metadata.delta_path) == [0, 0]]
        blocks = [m.delta.add_block.WhichOneof("type") for m in here]
        assert len(blocks) == 2 and None not in blocks and blocks[0] != blocks[1], blocks
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        assert "with st.container() if ready else isolation.clean_area():" in src

    def test_the_part_that_needs_the_numbers_is_drawn_after_them(self):
        """Drawn before the load, "Data quality" answered "available once the data
        has finished loading" with the numbers already on screen — and a popover
        does not rerun the page, so that was the answer until another click."""
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        page = src[src.index("def _page("):src.index("def _prebuild()")]
        before, after = page.split("_warm_up(scope, cold)")
        assert "if ready:\n        finish_bar()" in before
        assert "if not ready:\n        finish_bar()" in after
        bar = src[src.index("def _utility_bar("):src.index("def _creds_ok()")]
        assert bar.index("def finish()") < bar.index("finding_count(")


# ── a failure is not an answer ───────────────────────────────────────────────
class TestFailuresAreNotCached:
    """`except` inside a cached function hands the cache the fallback: one refused
    request at 9:00, and until the next morning "no case has priority Highest"."""

    @pytest.mark.parametrize("fn", [bl._small_nr_cases, bl._smoke_cases])
    def test_membership_raises(self, monkeypatch, fn):
        def boom(scope):
            raise RuntimeError("429")
        monkeypatch.setattr(bl, "_load_scope", boom)
        with pytest.raises(RuntimeError):
            fn.__wrapped__("website")

    def test_the_evidence_is_empty_now_and_built_at_the_next_click(self, monkeypatch):
        answers = [RuntimeError("429"), pd.DataFrame({"x": [1]})]

        def build(bu, scope, run):
            out = answers.pop(0)
            if isinstance(out, Exception):
                raise out
            return out
        monkeypatch.setattr(bl, "_build_tile_evidence", build)
        assert bl._tile_evidence("Drogas", "website").empty
        assert len(bl._tile_evidence("Drogas", "website")) == 1

    def test_no_cached_function_swallows_an_exception(self):
        """Any cached function whose handler returns a value would do it again."""
        import ast
        found = []
        for f in (ROOT / "src").rglob("*.py"):
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.FunctionDef):
                    continue
                if not any("cache" in ast.unparse(d) for d in node.decorator_list):
                    continue
                for h in (n for n in ast.walk(node) if isinstance(n, ast.ExceptHandler)):
                    broad = h.type is None or ast.unparse(h.type) == "Exception"
                    if broad and any(isinstance(n, ast.Return) for n in ast.walk(h)):
                        found.append(f"{f.name}:{node.name}")
        assert found == []


class TestTheEvidenceIsBuiltFromOneBu:
    def test_only_the_bus_own_cases_are_read(self, monkeypatch):
        """Every case of the scope became a dict to explain one BU's rows: 4.7 s of
        the 4.9 s the first click on a BU took."""
        raw = pd.DataFrame([{"case_id": i, "title": f"t{i}", "url": "u", "labels": ["x"],
                             "status_Automation Status": "Automated"} for i in range(1, 501)])
        monkeypatch.setattr(bl, "_load_scope", lambda scope: (raw, pd.DataFrame(), []))
        read = []
        original = pd.DataFrame.to_dict
        monkeypatch.setattr(pd.DataFrame, "to_dict",
                            lambda self, *a, **k: read.append(len(self)) or original(self, *a, **k))
        out = bl._evidence_frame(_expanded({"automated": 3}), "website")
        assert read == [3]
        assert out["Title"].tolist() == ["t1", "t2", "t3"]
        assert set(out["Deciding Value"]) == {"Automated"}


class TestThePreBuildIsRead:
    def test_the_pre_build_and_a_click_share_one_entry(self, monkeypatch):
        """Streamlit keys a cache on the arguments as they are passed: without the
        run, the pre-build filled an entry no click ever asked for."""
        calls = []
        monkeypatch.setattr(bl, "_build_tile_evidence",
                            lambda *a, **k: calls.append((a, k)) or pd.DataFrame())
        bl._tile_evidence("Drogas", "website")                    # the pre-build
        bl._tile_evidence("Drogas", "website", bl.RUN_BIG)        # the click
        assert calls[0] == calls[1] == (("Drogas", "website", bl.RUN_BIG), {})


# ── Coverage by area ─────────────────────────────────────────────────────────
class TestCoverageDevices:
    @staticmethod
    def _table(devices):
        rows = pd.DataFrame([{"case_id": i, "section_path": f"A{i % 2} > X", "device": d}
                             for i, d in enumerate(devices, 1)])
        cases = rows[["case_id", "section_path"]].drop_duplicates()
        out, _chain = cov._coverage_table(cases, rows, set(rows["case_id"]), expanded=rows)
        return out

    def test_a_phone_platform_is_not_unspecified(self):
        """The Mobile App table read Desktop 0, Mobile 0, Unspecified 54."""
        out = self._table(["Android", "iOS", "iOS"])
        assert [c for c in out.columns if c.startswith("dev_")] == ["dev_iOS", "dev_Android"]
        assert out["dev_iOS"].sum() == 2 and out["automated"].sum() == 3

    def test_an_api_test_says_api(self):
        assert [c for c in self._table(["API"]).columns if c.startswith("dev_")] == ["dev_API"]

    def test_the_devices_add_up_to_automated_on_every_row(self):
        out = self._table(["Desktop", "Mobile", "Desktop", "Watch"])
        dev = [c for c in out.columns if c.startswith("dev_")]
        assert dev == ["dev_Desktop", "dev_Mobile", "dev_Watch"]    # unknown to us, still shown
        assert (out[dev].sum(axis=1) == out["automated"]).all()

    def test_the_other_slice_divides_rows_by_rows(self):
        n = cov._PIE_MAX_SLICES + 3
        table = pd.DataFrame([{"section": f"S{i:02}", "total": 10, "dev_Desktop": 4,
                               "dev_Mobile": 4, "automated": 8, "auto_unique": 2,
                               "coverage_pct": 80.0} for i in range(n)])
        chart = cov._build_pie(table, cov._area_color_map(table)).to_dict()
        rows = [r for d in chart["datasets"].values() for r in d if "section" in r]
        other = next(r for r in rows if r["section"].startswith("Other"))
        assert other["coverage_pct"] == 80.0            # it said 20.0, on unique cases

    def test_the_distance_from_the_target_is_in_points(self):
        import inspect
        assert "pts vs" in inspect.getsource(cov._render_coverage_section)


class TestTheWindowOpensOnTheTablesRun:
    @pytest.mark.parametrize("scope, run, view", [
        ("website", bl.RUN_SMOKE, cov._VIEW_SMOKE),
        ("website", bl.RUN_PS, cov._VIEW_PS),
        ("website", bl.RUN_BIG, cov._VIEW_REGR),
        ("website", bl.RUN_SMALL, cov._VIEW_REGR),          # Coverage has no such view
        ("mobile_app", bl.RUN_BIG, cov._VIEW_REGR_MAPP),
        ("mobile_app", bl.RUN_SMOKE, cov._VIEW_SMOKE),
    ])
    def test_coverage_starts_there_too(self, monkeypatch, scope, run, view):
        state = {}
        monkeypatch.setattr(cov.st, "session_state", state)
        cov.start_on(scope, "Drogas", run)
        assert state == {f"cov_view_{scope}_Drogas": view}


class TestTheOverviewAgreesWithTheTable:
    def test_production_sanity_is_the_runs_automated(self, monkeypatch):
        """Drogas: 282 in this window and 230 in the table, under one name."""
        from src.ui import overview_tab as ov
        exp = {("Drogas", "website"): _expanded({"automated": 3, "backlog": 2}),
               ("Drogas", "mobile_app"): _expanded({"automated": 7})}
        asked = []
        monkeypatch.setattr(bl, "_run_data",
                            lambda run, scope: asked.append(run) or (None, exp, {}))
        rows = ov._sanity_rows("website")
        assert asked == [bl.RUN_PS]
        assert rows["bu"].value_counts().to_dict() == {"Drogas": 3}

    def test_a_count_of_rows_is_not_called_cases(self, monkeypatch):
        import contextlib
        import types

        from src.ui import overview_tab as ov
        drawn = []
        monkeypatch.setattr(ov, "st", types.SimpleNamespace(
            markdown=lambda html, **k: drawn.append(html),
            expander=lambda *a, **k: contextlib.nullcontext(),
            tabs=lambda names: [contextlib.nullcontext()] * len(names)))
        monkeypatch.setattr(ov, "_breakdown_table", lambda *a: None)
        rows = pd.DataFrame({"case_id": [1, 1, 2], "device": ["Desktop", "Mobile", "Desktop"]})
        ov._metric_card("All Automated", rows, "#000000", meaning="what it is")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", drawn[0]))
        assert "3 rows · 2 cases" in text and "what it is" in text


# ── what is switched off ─────────────────────────────────────────────────────
class TestSwitchedOff:
    def test_the_page_imports_nothing_of_a_feature_that_is_off(self):
        """Not only hidden: no Gemini client, no Jira matcher, no snapshot build."""
        import subprocess
        import sys
        code = ("import sys, logging; logging.disable(50); import app; "
                "print(sorted(m for m in sys.modules if m.startswith('src.') and "
                "any(w in m for w in ('leakage', 'chat_assistant', 'gemini'))))")
        out = subprocess.run([sys.executable, "-W", "ignore", "-c", code], cwd=ROOT,
                             capture_output=True, text=True, timeout=120).stdout.strip()
        if not (features.AI_ASSISTANT or features.LEAKAGE):
            assert out.splitlines()[-1] == "[]"

    def test_the_page_does_not_explain_or_offer_them(self):
        from src import methodology
        from src.ui import styles
        if not features.LEAKAGE:
            assert "Leakage" not in methodology.METHODOLOGY_MD
        if not features.AI_ASSISTANT:
            assert "ai_chat_form_" not in styles._css()
        for text in (methodology.METHODOLOGY_MD, methodology.METHODOLOGY_FOR_LLM):
            assert "@@" not in text

    def test_each_comes_back_whole_with_its_switch(self, monkeypatch):
        import importlib

        from src import methodology
        from src.ui import styles
        # Each module's own `features`: the deploy-guard tests re-import src/, and
        # this file may be holding the copy from before.
        for module in {id(m.features): m.features for m in (methodology, styles)}.values():
            monkeypatch.setattr(module, "LEAKAGE", True)
            monkeypatch.setattr(module, "AI_ASSISTANT", True)
        try:
            again = importlib.reload(methodology)
            assert "**Leakage** — counted per release" in again.METHODOLOGY_MD
            assert "Leakage is per RELEASE" in again.METHODOLOGY_FOR_LLM
            assert "ai_chat_form_" in styles._css()
        finally:
            monkeypatch.undo()
            importlib.reload(methodology)
