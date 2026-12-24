import copy
import csv
import io
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import app


class ScenarioTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            dict(id="a", name="A", daily_units=15, saved_units_if_opt=5, is_cand=True),
            dict(id="b", name="B", daily_units=55, saved_units_if_opt=30, tier="heavy"),
            dict(id="c", name="C", daily_units=20, saved_units_if_opt=10, weight=5,
                 has_check=True, is_cand=True),
            dict(id="d", name="D", daily_units=10, saved_units_if_opt=2),
        ]
        self.data = {"simulator": {"all_items": self.items}}
        self.rows = app.build_scenarios(self.data)

    def test_order(self):
        self.assertEqual([(x["id"], x["title"]) for x in self.rows], [
            ("current", "현재 그대로"), ("candidates", "추천 루틴 최적화"),
            ("browser", "고비용 루틴부터"), ("all", "가능한 전부 적용")])

    def check_row(self, i, saved, life, names):
        x = self.rows[i]
        self.assertEqual([x[k] for k in ("daily_units", "saved_units", "saved_pct", "life",
                                         "monthly_saved", "routines", "top_moves")],
                         [100-saved, saved, saved, life, saved*30, len(names), list(names[:3])])

    def test_current(self):
        self.check_row(0, 0, 1, "")

    def test_candidates(self):
        self.check_row(1, 5, 1.05, "A")

    def test_browser(self):
        self.check_row(2, 40, 1.67, "BC")

    def test_all(self):
        self.check_row(3, 47, 1.89, "BCAD")

    def test_empty_and_bad(self):
        for items in (None, [], "oops", {}, [None, dict(daily_units=-1, saved_units_if_opt="nan"),
                                            dict(daily_units="bad", saved_units_if_opt=-2)]):
            self.assertEqual(app.build_scenarios({"simulator": {"all_items": items}}),
                             app.build_scenarios({}))
        self.assertIsNone(app.build_scenarios({})[0]["life"])

    def test_zero_after(self):
        self.items[:] = [dict(daily_units=0.1, saved_units_if_opt=0.1)]
        row = app.build_scenarios(self.data)[3]
        self.assertEqual((row["life"], row["saved_pct"], row["monthly_saved"]), (None, 100, 3))

    def test_load_contract(self):
        self.assertEqual(app.empty_payload()["scenarios"], [])
        data = app.api_load(root="/nonexistent/pickle-scenario-test")
        self.assertEqual(data["scenarios"], app.build_scenarios(data))

    def test_no_savings(self):
        self.items[:] = [dict(daily_units=3)]
        self.assertTrue(all(x["life"] == 1 and not x["routines"] for x in app.build_scenarios(self.data)))

    def test_immutable(self):
        before = copy.deepcopy(self.data)
        app.build_scenarios(self.data)
        self.assertEqual(self.data, before)

    def test_json(self):
        self.data.update(scan=dict(dir="/home/private", ok=True), env={"X": "private"},
                         token="private", date=Path("sample"))
        self.items[0]["name"] = "/Users/private API_KEY=private"
        report = app.build_report_json(self.data)
        self.assertNotIn("private", report + app.build_report_csv(self.data))
        parsed = json.loads(report)
        self.assertEqual(len(parsed["scenarios"]), 4)
        self.assertEqual(parsed["date"], "sample")
        self.assertTrue(parsed["scan"]["ok"])

    def csv_rows(self):
        text = app.build_report_csv(self.data)
        self.assertTrue(text.startswith("\ufeff"))
        return list(csv.reader(io.StringIO(text[1:], newline="")))

    def test_csv_table(self):
        self.items[2]["exec_rate"] = 0.675
        rows = self.csv_rows()
        self.assertEqual(rows[0], "루틴명,성격,사전체크,작업무게,하루실행,실측실행률(%),일일유닛,최적화시절약유닛,권장단계".split(","))
        self.assertEqual([r[0] for r in rows[1:]], list("BCAD"))
        self.assertEqual([r[-1] for r in rows[1:]], ["고비용", "check.sh 적용됨", "후보", "일반"])
        self.assertEqual(rows[2][2:6:3], ["Y", "68"])

    def test_csv_formulas(self):
        for name in ("=cmd", "+1", "@x", "-3", "\tx", "\rx"):
            self.items[1].update(name=name, kind=name)
            self.assertEqual(self.csv_rows()[1][:2], ["'"+name]*2)

    def test_csv_quotes(self):
        name = '가,"나"\r\n다'
        self.items[1].update(name=name, kind="@"*300)
        self.assertEqual(self.csv_rows()[1][:2], [name, "'" + "@"*199])

    def test_download(self):
        self.data["scenarios"] = self.rows
        with patch.object(app, "api_load", return_value=self.data):
            for fmt, mime, body in [("csv", "text/csv", "\ufeff루틴명"), ("json", "application/json", '"scenarios"'),
                                    ("md", "text/markdown", "## 시나리오 비교")]:
                r = app.app.test_client().get("/api/report?format="+fmt)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.content_type, mime+"; charset=utf-8")
                self.assertRegex(r.headers["Content-Disposition"],
                                 r'^attachment; filename="pickle-credit-report-\d{8}-\d{4}\.'+fmt+'"$')
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
                self.assertIn(body, r.get_data(as_text=True))

    def test_bad_format(self):
        r = app.app.test_client().get("/api/report?format=xml")
        self.assertEqual((r.status_code, r.json), (400, {"error": "지원하지 않는 형식입니다."}))

    def test_fallback(self):
        with patch.object(app, "api_load", side_effect=ValueError("private")):
            r = app.app.test_client().get("/api/report?format=json")
            self.assertEqual(r.json["scenarios"], [])
            self.assertNotIn(b"private", r.data)

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_simulator(self):
        html = Path(app.__file__).with_name("index.html").read_text(encoding="utf8")
        js = html[html.index("const scenarioRules"):html.index('document.getElementById("budgetRange").addEventListener')]
        js = html[html.index("function esc("):html.index("// prompt:")] + js
        self.items.append(dict(id="e", name="<img>", daily_units=100, saved_units_if_opt=0.1))
        script = 'const STATE=' + json.dumps(self.data) + ';' + """
        const simDisabledIds = new Set(), elements = {};
        const document = {getElementById(id) {return elements[id] ??= {
          value: 100, style:{}, classList:{toggle(){}}, querySelectorAll(){return []},
          addEventListener(type, cb){this[type]=cb}
        }}};
        """ + js + """
        const apply = scenario => scenarioList.click({target:{closest:()=>({dataset:{scenario}})}});
        apply("current");
        if (!simDisabledIds.has("e") || elements.simAfterUnits.textContent !== 200) throw Error();
        apply("all");
        if (simDisabledIds.size || elements.simAfterUnits.textContent !== 152.9 ||
            !elements.simVerdict.textContent.includes("153%") || elements.meterFill.style.width !== "100%" ||
            elements.simTopList.innerHTML.includes("<img>")) throw Error();
        console.log(JSON.stringify(computeScenarios(STATE.simulator.all_items)));
        """
        self.assertEqual(json.loads(subprocess.check_output(["node", "-e", script])),
                         app.build_scenarios(self.data))
