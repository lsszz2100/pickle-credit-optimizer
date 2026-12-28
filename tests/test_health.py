import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import app


FULL = {"total": 30, "optimized": 30, "history": {"saved_30d": 25}}
PARTIAL = {"total": 4, "optimized": 3, "history": {"saved_30d": 1, "ai_30d": 1},
           "timetable": {"peaks": [{"count": 3}]}, "stale": [{}],
           "risks": [{"level": "high"}, {"level": "low"}], "frequent": [{}]}
HTML = Path(app.__file__).with_name("index.html").read_text(encoding="utf8")


class HealthTests(unittest.TestCase):
    def check_score(self, data, score, grade):
        health = app.build_health(data)
        self.assertEqual((health["score"], health["grade"]), (score, grade))
        self.assertEqual(sum(f["points"] for f in health["factors"]), score)
        self.assertEqual(len(health["factors"]), 5)

    def test_extremes(self):
        self.check_score(FULL, 100, "S")
        for data in ({}, None, {"total": 0}, app.empty_payload()):
            self.check_score(data, 0, "D")

    def test_boundaries(self):
        for score, grade, optimized, saved, stale in [
            (90, "S", 30, 15, 0), (89, "A", 29, 15, 0),
            (75, "A", 30, 0, 0), (74, "B", 29, 0, 0),
            (60, "B", 15, 0, 0), (59, "C", 14, 0, 0),
            (40, "C", 0, 0, 1), (39, "D", 4, 0, 2)
        ]:
            self.check_score({"total": 30, "optimized": optimized, "stale": [{}] * stale,
                              "history": {"saved_30d": saved, "ai_30d": 25 - saved}}, score, grade)

    def test_factors(self):
        health = app.build_health(PARTIAL)
        self.assertEqual([f["points"] for f in health["factors"]], [22, 12, 8, 5, 10])
        self.assertIn("고위험", health["top_tip"])
        for n, spread in enumerate([15, 12, 12, 8, 8, 4, 4]):
            data = dict(FULL, timetable={"peaks": [{"count": n}]}, frequent=[{}] * n, stale=[{}] * n)
            points = [f["points"] for f in app.build_health(data)["factors"]]
            self.assertEqual(points[2:], [spread] + [max(0, 15 - n * 5)] * 2)

    def test_invalid(self):
        for value in (-1, "7", None, True, [], {}, 1.5, float("nan"), float("inf"), 10**400):
            data = dict(total=2, optimized=value, history={"saved_30d": value}, stale=value,
                        risks=[None, value], frequent=value, timetable={"peaks": [value]})
            self.check_score(data, 45, "C")
        self.check_score(dict(FULL, optimized=99), 100, "S")

    def test_load(self):
        with tempfile.TemporaryDirectory() as root:
            for data in (app.api_load(root=root), app.empty_payload(root=root)):
                self.assertEqual(data["health"], app.build_health(data))

    def test_reports(self):
        health = app.build_health(PARTIAL)
        self.assertEqual(json.loads(app.build_report_json(PARTIAL))["health"], health)
        report = app.build_report(PARTIAL)
        for part in ("## 루틴 건강 점수", "57/100점", "C등급", health["headline"], health["top_tip"]):
            self.assertIn(part, report)
        for f in health["factors"]:
            self.assertIn(f"{f['label']} {f['points']}/{f['max']}", report)

    def test_card(self):
        for part in ('id="healthCard"', 'id="healthBody"', "function computeHealth(", "renderHealth(STATE"):
            self.assertIn(part, HTML)

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_manual_health(self):
        cases = [FULL, PARTIAL, {}, None, {"total": 5, "optimized": "3", "history": None}]
        cases.extend(dict(FULL, optimized=n, timetable={"peaks": [{"count": n}]}) for n in range(31))
        js = HTML[HTML.index("function esc("):HTML.index("// prompt:")]
        js += HTML[HTML.index("function computeHealth("):HTML.index("function renderMine(")]
        js += HTML[HTML.index("const MANUAL_KEY ="):HTML.index("function renderManualList(")]
        js += """
        const localStorage = {getItem: () => JSON.stringify([
          {name:"a", hour:1.5, kind:"constructor", period:"1h", hasCheck:"false"},
          {name:"b", hour:9, kind:"mail", period:"1d", hasCheck:true}, null
        ])};
        function computeScenarios() { return []; }
        loadManual();
        const state = computeManualState();
        if (state.frequent.length !== 1 || state.risks.length !== 1 || state.optimized !== 1 ||
            state.timetable.peaks.length !== 1) throw Error();
        const el = {}, document = {getElementById: () => el};
        const unsafe = computeHealth(state);
        unsafe.top_tip = unsafe.factors[0].label = '<img>';
        renderHealth(unsafe);
        if (el.innerHTML.includes('<img>') || !el.innerHTML.includes('&lt;img&gt;')) throw Error();
        console.log(JSON.stringify([state, cases.map(computeHealth)]));
        """
        state, results = json.loads(subprocess.check_output(["node", "-e", "const cases=" + json.dumps(cases) + ";" + js]))
        self.assertEqual(state["health"], app.build_health(state))
        self.assertEqual(results, [app.build_health(data) for data in cases])
