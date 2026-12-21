"""The static snapshot (`src/static_export.py`): the app's own figures, in one
self-contained page that carries nothing it should not.

The page is uploaded by hand to an internal dashboard host and read by people
who receive a link, so three things are held here:
- every figure is `backlog_tab._stats` output, never recomputed;
- the file needs nothing from the network and names no host or credential;
- the app itself does not change (it never imports the export).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pandas as pd
import pytest

from src import static_export as se
from src.ui import backlog_tab as bl

ROOT = Path(__file__).resolve().parent.parent


def _expanded(rows):
    """Classified baseline rows: (case, country, device, category)."""
    return pd.DataFrame(rows, columns=["case_id", "country_label", "device", "category"])


def _auto(expanded):
    a = expanded[expanded["category"] == "automated"][["case_id", "country_label", "device"]]
    return a.assign(framework="java").reset_index(drop=True)


KV = _expanded([
    (1, "NL", "Desktop", "automated"), (1, "NL", "Mobile", "automated"),
    (1, "BE", "Desktop", "partially_automated"), (2, "NL", "Desktop", "backlog"),
    (3, "BE", "Mobile", "not_applicable"), (4, "NL", "Desktop", "to_be_updated"),
])
DRG = _expanded([
    (10, "LT", "Desktop", "automated"), (11, "LV", "Desktop", "automated"),
    (12, "LT", "Mobile", "backlog"),
])


def _summary_row(bu, scope_display, s):
    row = dict.fromkeys(bl._SUMMARY_COLUMNS, 0)
    row.update({"BU": bu, "Scope": scope_display, "Total": s["total"],
                "Automated": s["automated"], "Coverage %": round(s["cov_total"], 1),
                "Coverage excl. Partially %": round(s["cov_ex_partial"], 1)})
    return row


@pytest.fixture
def fake_runs(monkeypatch):
    """The website scope with two BUs on Big No-Regression only."""
    frames = {("Kruidvat", "website"): KV, ("Drogas", "website"): DRG}
    autos = {k: _auto(v) for k, v in frames.items()}
    summary = pd.DataFrame([_summary_row(bu, "Website", bl._stats(e, autos[(bu, sc)]))
                            for (bu, sc), e in frames.items()])

    def run_data(run, scope):
        if scope == "website" and run == bl.RUN_BIG:
            return summary, frames, autos
        return pd.DataFrame(), {}, {}

    monkeypatch.setattr(bl, "_run_data", run_data)
    return frames, autos


def _stats_of(packed):
    return dict(zip(se.FIELDS, packed))


def _data_block(page: str) -> dict:
    m = re.search(r"const DATA = (.*?);\n\(function", page, re.DOTALL)
    assert m, "the DATA block is missing"
    return json.loads(m.group(1).replace("<\\/", "</"))


class TestFigures:
    def test_every_figure_is_the_apps_own(self, fake_runs):
        frames, autos = fake_runs
        data = se.build_snapshot()
        assert [s["scope"] for s in data["scopes"]] == ["Website"]
        run = data["scopes"][0]["runs"][0]
        assert run["run"] == bl.RUN_BIG
        for row in run["rows"]:
            key = (row["bu"], "website")
            want = bl._stats(frames[key], autos[key])
            got = _stats_of(row["stats"])
            for f in se.FIELDS:
                expected = float(f"{want[f]:.1f}") if f in se._PERCENT else want[f]
                assert got[f] == expected, (row["bu"], f)

    @pytest.mark.usefixtures("fake_runs")
    def test_the_scope_total_is_stats_over_every_bu(self):
        total = _stats_of(se.build_snapshot()["scopes"][0]["runs"][0]["total"])
        assert total["total"] == len(KV) + len(DRG)
        assert total["automated"] == 4
        assert total["cov_total"] == float(f"{4 / 9 * 100:.1f}")

    @pytest.mark.usefixtures("fake_runs")
    def test_every_country_and_device_slice_goes_through_stats(self):
        row = next(r for r in se.build_snapshot()["scopes"][0]["runs"][0]["rows"]
                   if r["bu"] == "Kruidvat")
        assert row["countries"] == [["BE", "Belgium"], ["NL", "Netherlands"]]
        assert row["devices"] == ["Desktop", "Mobile"]
        sub = KV[(KV["country_label"] == "NL") & (KV["device"] == "Desktop")]
        got = _stats_of(row["cells"]["NL|Desktop"])
        assert got["total"] == len(sub) == 3
        assert got["automated"] == 1
        assert got["cov_total"] == float(f"{1 / 3 * 100:.1f}")
        assert len(row["cells"]) == 9

    def test_a_slice_with_no_rows_is_absent_so_the_page_can_say_so(self, fake_runs):
        row = next(r for r in se.build_snapshot()["scopes"][0]["runs"][0]["rows"]
                   if r["bu"] == "Drogas")
        assert "LV|Mobile" not in row["cells"]
        assert len(row["cells"]) == 9 - 1

    def test_the_coverage_colour_is_the_apps_rag(self, fake_runs):
        rows = se.build_snapshot()["scopes"][0]["runs"][0]["rows"]
        drg = next(r for r in rows if r["bu"] == "Drogas")
        assert drg["cov_color"] == bl.coverage_health(66.7)[1]

    def test_runs_without_rows_are_left_out(self, fake_runs):
        runs = se.build_snapshot()["scopes"][0]["runs"]
        assert [r["run"] for r in runs] == [bl.RUN_BIG]

    def test_nothing_at_all_writes_nothing(self, monkeypatch, tmp_path):
        monkeypatch.setattr(bl, "_run_data", lambda run, scope: (pd.DataFrame(), {}, {}))
        with pytest.raises(se.ExportError):
            se.build_snapshot()
        assert not (tmp_path / "index.html").exists()

    def test_a_summary_that_disagrees_with_its_detail_stops_the_export(
            self, fake_runs, monkeypatch):
        frames, autos = fake_runs
        bad = pd.DataFrame([_summary_row("Kruidvat", "Website",
                                         {**bl._stats(KV, autos[("Kruidvat", "website")]),
                                          "total": 999})])
        monkeypatch.setattr(bl, "_run_data", lambda run, scope: (
            (bad, frames, autos) if scope == "website" and run == bl.RUN_BIG
            else (pd.DataFrame(), {}, {})))
        with pytest.raises(se.ExportError):
            se.build_snapshot()


class TestPage:
    def test_one_data_block_and_it_is_the_snapshot(self, fake_runs):
        data = se.build_snapshot()
        page = se.render_html(data)
        assert page.count("const DATA = ") == 1
        assert _data_block(page) == json.loads(json.dumps(data))

    def test_nothing_is_loaded_from_anywhere(self, fake_runs):
        page = se.render_html(se.build_snapshot()).lower()
        for needle in ("http://", "https://", "<link", " src=", "@import", "url(",
                       "fetch(", "xmlhttprequest", "websocket", "@font-face"):
            assert needle not in page, needle

    def test_no_string_in_the_data_can_close_the_script(self, fake_runs, monkeypatch):
        data = se.build_snapshot()
        data["scopes"][0]["runs"][0]["rows"][0]["bu"] = "</script><b>x"
        page = se.render_html(data)
        assert page.count("</script>") == 1
        assert _data_block(page)["scopes"][0]["runs"][0]["rows"][0]["bu"] == "</script><b>x"

    def test_the_colours_are_the_apps(self, fake_runs):
        page = se.render_html(se.build_snapshot())
        assert f"--brand:{bl.COLORS['brand']}" in page

    def test_no_arithmetic_on_figures_in_the_page(self):
        """The page looks figures up; the only operators allowed near them are
        the comparisons that pick what to show."""
        script = se.TEMPLATE.read_text(encoding="utf-8").split("<script>")[1]
        assert not re.search(r"v\([^)]*\)\s*[-+*/]\s*v\(", script)
        assert "/ 100" not in script and "* 100" not in script


class TestNothingLeaks:
    @pytest.mark.parametrize("bad", [
        "elabaswatson.testrail.io", "https://example.org", "Authorization: Basic",
        "TESTRAIL_API_KEY",
    ])
    def test_the_guard_refuses(self, fake_runs, tmp_path, monkeypatch, bad):
        monkeypatch.setattr(se, "_secret_values", list)
        data = se.build_snapshot()
        data["scopes"][0]["runs"][0]["rows"][0]["bu"] = bad
        with pytest.raises(se.ExportError):
            se.write(data, tmp_path)
        assert not (tmp_path / "index.html").exists()

    def test_the_credentials_themselves_are_looked_for(self, fake_runs, tmp_path,
                                                       monkeypatch):
        monkeypatch.setattr(se, "_secret_values", lambda: ["s3cr3t-value"])
        data = se.build_snapshot()
        data["scopes"][0]["runs"][0]["rows"][0]["bu"] = "x S3CR3T-VALUE x"
        with pytest.raises(se.ExportError) as err:
            se.write(data, tmp_path)
        assert "s3cr3t" not in str(err.value).lower()

    def test_a_clean_page_is_written(self, fake_runs, tmp_path, monkeypatch):
        monkeypatch.setattr(se, "_secret_values", lambda: ["s3cr3t-value"])
        path = se.write(se.build_snapshot(), tmp_path / "2026-12-15")
        assert path.name == "index.html" and path.read_text(encoding="utf-8")

    def test_the_scan_reports_counts_and_context(self):
        rep = se.scan_report("Watsons Turkey and an API")
        assert rep["key"]["count"] == 1 and "Turkey" in rep["key"]["examples"][0]
        assert rep["api"]["count"] == 1 and rep["token"]["count"] == 0


class TestCommand:
    def test_without_secrets_it_says_where_they_go(self, monkeypatch, capsys):
        def boom(cls):
            raise se.tr.TestRailError("Missing TestRail secrets.")
        monkeypatch.setattr(se.tr.TestRailCredentials, "from_secrets", classmethod(boom))
        assert se.main([]) == 2
        assert "secrets.toml" in capsys.readouterr().err

    @pytest.mark.usefixtures("fake_runs")
    def test_the_command_writes_the_page_and_reports_on_it(self, monkeypatch, tmp_path, capsys):
        creds = se.tr.TestRailCredentials("https://host.invalid", "someone-x", "value-x")
        monkeypatch.setattr(se.tr.TestRailCredentials, "from_secrets",
                            classmethod(lambda cls: creds))
        assert se.main(["--out", str(tmp_path)]) == 0
        err = capsys.readouterr().err
        assert (tmp_path / "index.html").exists()
        assert "Website / Smoke" in err and "token: 0" in err
        assert "someone-x" not in err and "value-x" not in err

    def test_a_testrail_failure_writes_nothing(self, monkeypatch, tmp_path, capsys):
        creds = se.tr.TestRailCredentials("https://host.invalid", "someone-x", "value-x")
        monkeypatch.setattr(se.tr.TestRailCredentials, "from_secrets",
                            classmethod(lambda cls: creds))

        def down(run, scope):
            raise se.tr.TestRailError("GET get_cases: 500")
        monkeypatch.setattr(bl, "_run_data", down)
        assert se.main(["--out", str(tmp_path)]) == 1
        assert "Export stopped" in capsys.readouterr().err
        assert not (tmp_path / "index.html").exists()

    def test_exports_are_never_committed(self):
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        assert "exports/" in ignored

    def test_the_app_does_not_run_the_export(self):
        for path in [ROOT / "app.py", *(ROOT / "src").rglob("*.py")]:
            if path.name == "static_export.py":
                continue
            assert "static_export" not in path.read_text(encoding="utf-8"), path
