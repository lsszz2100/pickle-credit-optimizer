"""피클 루틴 크레딧 절약 진단기 · 단위 테스트

다양한 피클 유저 환경을 흉내 낸 임시 워크스페이스로 검사한다.
실행: python3 -m unittest discover -s tests -v
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as credit  # noqa: E402

NOW = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc)
KST = timezone(timedelta(hours=9))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def make_routine(root, folder, title="루틴", schedule="  - repeat: daily\n    at: '09:00'",
                 body="본문", state=None, registered_days_ago=20, check=False,
                 runs_offsets_hours=(), meta_raw=None, frontmatter=True, raw_action=None):
    path = os.path.join(root, folder)
    os.makedirs(path, exist_ok=True)
    if raw_action is not None:
        write(os.path.join(path, "action.md"), raw_action)
    else:
        head = "---\n" if frontmatter else ""
        if frontmatter:
            head += f'title: "{title}"\nkind: scheduled-action\n'
            if state:
                head += f"state: {state}\n"
            if schedule:
                if schedule.lstrip().startswith("-") or schedule.lstrip().startswith("  -"):
                    head += f"schedule:\n{schedule}\n"
                else:
                    head += f"schedule: {schedule}\n"   # 단일 문자열 형태
            head += "---\n\n"
        write(os.path.join(path, "action.md"), head + body + "\n")

    if meta_raw is not None:
        write(os.path.join(path, "meta.json"), meta_raw)
    elif registered_days_ago is not None:
        reg = NOW - timedelta(days=registered_days_ago)
        write(os.path.join(path, "meta.json"),
              json.dumps({"registered_at": reg.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}))

    if check:
        write(os.path.join(path, "check.sh"), "#!/bin/sh\nexit 1\n")
    for hours in runs_offsets_hours:
        stamp = (NOW - timedelta(hours=hours)).strftime("%Y%m%dT%H%M%SZ")
        write(os.path.join(path, "runs", stamp, "log.md"), "# run\n")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="credit-test-")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def load(self, now=NOW, root=None):
        return credit.api_load(now=now, root=root or self.root)


class TestEnvironment(Base):
    def test_missing_dir(self):
        payload = self.load(root=os.path.join(self.root, "nope"))
        self.assertEqual(payload["total"], 0)
        self.assertFalse(payload["scan"]["ok"])
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(len(payload["timetable"]["hourly"]), 24)

    def test_empty_dir(self):
        payload = self.load()
        self.assertEqual(payload["total"], 0)
        self.assertTrue(payload["scan"]["ok"])
        self.assertEqual(payload["simulator"]["total_daily_units"], 0)

    def test_folder_without_action_md(self):
        os.makedirs(os.path.join(self.root, "empty-folder"))
        payload = self.load()
        self.assertEqual(payload["total"], 0)
        self.assertTrue(any(s["reason"] == "action.md 없음" for s in payload["scan"]["skipped"]))

    def test_system_folders_ignored(self):
        make_routine(self.root, "heartbeat")
        make_routine(self.root, "explore-offer-review")
        make_routine(self.root, "real-routine")
        self.assertEqual(self.load()["total"], 1)

    def test_no_frontmatter(self):
        make_routine(self.root, "plain", frontmatter=False, body="메일 확인만 한다")
        payload = self.load()
        self.assertEqual(payload["total"], 1)
        item = payload["simulator"]["all_items"][0]
        self.assertEqual(item["name"], "plain")          # 폴더명이 제목
        self.assertFalse(item["schedule_ok"])

    def test_broken_yaml(self):
        broken = '---\ntitle: "깨진 루틴\nschedule: [\n  - repeat: daily\n---\n본문 메일 감시\n'
        make_routine(self.root, "broken", raw_action=broken)
        payload = self.load()
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["simulator"]["all_items"][0]["name"], "깨진 루틴")

    def test_invalid_meta_json(self):
        make_routine(self.root, "bad-meta", meta_raw="{not json")
        payload = self.load()
        self.assertEqual(payload["total"], 1)

    def test_meta_missing(self):
        make_routine(self.root, "no-meta", meta_raw=None, registered_days_ago=None)
        self.assertEqual(self.load()["total"], 1)

    def test_unicode_emoji_folder_and_html_title(self):
        make_routine(self.root, "📬-메일-감시", title="<img src=x onerror=alert(1)> 메일")
        payload = self.load()
        self.assertEqual(payload["total"], 1)
        self.assertIn("<img", payload["candidates"][0]["name"])  # 서버는 원문, 화면이 이스케이프


class TestReport(Base):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"CREDIT_ACTIONS_DIR": self.root})
        env.start()
        self.addCleanup(env.stop)
        self.client = credit.app.test_client()

    def test_summary_and_tables(self):
        report = credit.build_report({
            "scan": {"checked_at": "2026-12-10 19:00"},
            "total": 12, "optimized": 4,
            "history": {"saved_30d": 27, "ai_30d": 13, "days": [{"day": "월", "saved": 3, "ai": 1}]},
            "candidates": [{"name": "새 글", "kind": "감시", "saveMonthly": 45, "tip": "변경 확인"}],
            "risks": [{"name": "조회", "badge": "오류", "reason": "체크 실패"}],
            "timetable": {"peaks": [{"hour": 9, "count": 6}], "quiet_hours": [11]},
            "simulator": {"total_daily_units": 32, "max_save_units": 16},
        })
        for text in ("2026-12-10 19:00", "스캔 루틴 12개", "사전 체크 적용 4개", "무료 방어 27회",
                     "실제 AI 실행 13회", "| 새 글 | 감시 | 45 | 변경 확인 |", "## 위험성 · 오류 경고",
                     "| 조회 | 오류 | 체크 실패 |", "| 월 | 3 | 1 |", "9시(6개)", "11시",
                     "일일 소모 32 유닛", "일일 최대 절약 16 유닛"):
            self.assertIn(text, report)

    def test_missing_keys(self):
        report = credit.build_report({})
        self.assertEqual(report.count("## "), 10)
        self.assertEqual(report.count("- 없음"), 9)

    def test_escape(self):
        report = credit.build_report({
            "scan": {"checked_at": "<img onerror=x>"},
            "candidates": [{"name": "A|B\n<script>\tC\x00D"}],
        })
        self.assertIn(r"A\|B &lt;script&gt; C D", report)
        self.assertNotIn("<", report)
        self.assertEqual(credit._md_text("가" * 105), "가" * 100)

    def test_download_and_load(self):
        make_routine(self.root, "one", title="알림", check=True)
        data = self.client.get("/api/load").get_json()
        self.assertEqual((data["total"], data["optimized"]), (1, 1))
        self.assertEqual(len(data["history"]["days"]), 7)
        self.assertEqual(data["simulator"]["all_items"][0]["name"], "알림")
        res = self.client.get("/api/report")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content_type, "text/markdown; charset=utf-8")
        self.assertRegex(res.headers["Content-Disposition"],
                         r'^attachment; filename="pickle-credit-report-\d{8}-\d{4}\.md"$')
        self.assertEqual(res.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("사전 체크 적용 1개", res.get_data(as_text=True))

    def test_empty_and_missing_folder(self):
        for root in (self.root, os.path.join(self.root, "missing")):
            with patch.dict(os.environ, {"CREDIT_ACTIONS_DIR": root}):
                res = self.client.get("/api/report")
                self.assertEqual(res.status_code, 200)
                self.assertIn("스캔 루틴 0개", res.get_data(as_text=True))

    def test_broken_files(self):
        make_routine(self.root, "broken", raw_action="---\ntitle: [\n---", meta_raw="{")
        make_routine(self.root, "valid")
        res = self.client.get("/api/report")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("스캔하지 못했습니다", res.get_data(as_text=True))

    def test_scan_failure(self):
        with patch.object(credit, "api_load", side_effect=OSError("internal")):
            res = self.client.get("/api/report")
        self.assertEqual(res.status_code, 200)
        self.assertIn("스캔하지 못했습니다", res.get_data(as_text=True))
        self.assertNotIn("internal", res.get_data(as_text=True))


class TestScheduleParsing(Base):
    def test_mixed_hours(self):
        self.assertEqual(credit._hours_from_text("09, 15:00"), [9, 15])
        self.assertEqual(credit._hours_from_text("09:30:00, 15:00"), [9, 15])

    def per_day_for(self, schedule):
        make_routine(self.root, "r-" + str(len(os.listdir(self.root))), schedule=schedule)
        payload = self.load()
        return payload["simulator"]["all_items"][0]["runs_per_day"]

    def test_dict_daily(self):
        self.assertAlmostEqual(self.per_day_for("  - repeat: daily\n    at: 09:00"), 1.0)

    def test_dict_interval_15m(self):
        self.assertAlmostEqual(self.per_day_for("  - repeat: interval\n    every: 15m"), 96.0)

    def test_dict_interval_6h(self):
        self.assertAlmostEqual(self.per_day_for("  - repeat: interval\n    every: 6h"), 4.0)

    def test_dict_interval_12h(self):
        self.assertAlmostEqual(self.per_day_for("  - repeat: interval\n    every: 12h"), 2.0)

    def test_dict_once(self):
        self.assertAlmostEqual(self.per_day_for("  - repeat: once\n    date: 2026-12-31\n    at: 10:00"), 0.03)

    def test_dict_weekly_two_days(self):
        self.assertAlmostEqual(self.per_day_for("  - repeat: weekly\n    weekday: [mon, wed]\n    at: 15:00"), 2 / 7, delta=0.01)

    def test_string_daily(self):
        self.assertAlmostEqual(self.per_day_for('  - "daily 09:00"'), 1.0)

    def test_string_interval(self):
        self.assertAlmostEqual(self.per_day_for('  - "every 30m"'), 48.0)

    def test_string_weekly(self):
        self.assertAlmostEqual(self.per_day_for('  - "weekly mon,wed 15:00"'), 2 / 7, delta=0.01)

    def test_string_once(self):
        self.assertAlmostEqual(self.per_day_for('  - "once 2026-12-31 10:00"'), 0.03)

    def test_single_string_not_list(self):
        self.assertAlmostEqual(self.per_day_for("daily 08:30"), 1.0)

    def test_bare_interval_number(self):
        self.assertAlmostEqual(self.per_day_for("  - 30"), 48.0)

    def test_interval_cap(self):
        self.assertLessEqual(self.per_day_for("  - repeat: interval\n    every: 1m"), 1440.0)

    def test_unknown_schedule_falls_back(self):
        self.assertAlmostEqual(self.per_day_for("  - repeat: someday\n"), 1.0)

    def test_hours_collected(self):
        make_routine(self.root, "h1", schedule="  - repeat: daily\n    at: '09:00'")
        make_routine(self.root, "h2", schedule="  - repeat: daily\n    at: '15:30'")
        payload = self.load()
        self.assertEqual(payload["timetable"]["hourly"][9], 1)
        self.assertEqual(payload["timetable"]["hourly"][15], 1)
        self.assertEqual([p["hour"] for p in payload["timetable"]["peaks"]], [9, 15])


class TestStatesAndRuns(Base):
    def test_paused_and_disabled_skipped(self):
        make_routine(self.root, "p1", state="paused")
        make_routine(self.root, "p2", state="disabled")
        make_routine(self.root, "alive")
        payload = self.load()
        self.assertEqual(payload["total"], 1)
        self.assertIn("일시정지", [s["reason"] for s in payload["scan"]["skipped"]])

    def test_invalid_run_folder_names_ignored(self):
        path = make_routine(self.root, "r1", check=True)
        os.makedirs(os.path.join(path, "runs", "not-a-date"), exist_ok=True)
        os.makedirs(os.path.join(path, "runs", "20261340T999999Z"), exist_ok=True)
        write(os.path.join(path, "runs", "20261209T120000Z", "log.md"), "# run\n")
        payload = self.load()
        self.assertEqual(payload["simulator"]["all_items"][0]["runs_per_day"], 1.0)

    def test_exec_rate_capped(self):
        make_routine(self.root, "busy", schedule="  - repeat: daily\n    at: 09:00",
                     check=True, runs_offsets_hours=list(range(24)))
        item = self.load()["simulator"]["all_items"][0]
        self.assertLessEqual(item["exec_rate"], 1.0)
        self.assertGreaterEqual(item["exec_rate"], 0.0)

    def test_registered_today_has_no_past_days(self):
        make_routine(self.root, "new", schedule="  - repeat: daily\n    at: 09:00",
                     check=True, registered_days_ago=0)
        payload = self.load()
        days = payload["history"]["days"]
        self.assertEqual(sum(d["saved"] for d in days), 1)   # 오늘 하루만 계산

    def test_saved_never_negative(self):
        make_routine(self.root, "over", schedule="  - repeat: daily\n    at: 09:00",
                     check=True, runs_offsets_hours=[1, 2, 3, 4, 5, 6, 7, 8])
        payload = self.load()
        for day in payload["history"]["days"]:
            self.assertGreaterEqual(day["saved"], 0)
            self.assertGreaterEqual(day["ai"], 0)

    def test_year_boundary(self):
        make_routine(self.root, "nb", check=True)
        payload = self.load(now=datetime(2027, 1, 2, 3, 0, tzinfo=timezone.utc))
        days = [d["day"] for d in payload["history"]["days"]]
        self.assertEqual(days, ["12-27", "12-28", "12-29", "12-30", "12-31", "01-01", "01-02"])

    def test_symlink_escape_blocked(self):
        outside = tempfile.mkdtemp(prefix="outside-")
        try:
            write(os.path.join(outside, "action.md"), '---\ntitle: "밖"\nschedule:\n  - repeat: daily\n---\n본문\n')
            os.symlink(outside, os.path.join(self.root, "linked"))
            payload = self.load()
            self.assertEqual(payload["total"], 0)
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class TestClassification(Base):
    def classify(self, title, body=""):
        return credit.classify(title, title.lower().replace(" ", "-"), body)

    def weight(self, title, body=""):
        return credit.work_weight(title, "f", body)[0]

    def test_korean_mail(self):
        self.assertEqual(self.classify("메일 회신 확인")[0], "메일 감시")

    def test_english_mail(self):
        self.assertEqual(self.classify("Check Gmail inbox for replies")[0], "메일 감시")

    def test_english_outlook(self):
        self.assertEqual(self.classify("Outlook unread scan")[0], "메일 감시")

    def test_english_sync(self):
        self.assertEqual(self.classify("Sync repo to GitHub")[0], "동기화")

    def test_english_collect(self):
        self.assertEqual(self.classify("RSS digest collect")[0], "수집")

    def test_english_watch(self):
        self.assertEqual(self.classify("Watch price pages")[0], "공고·페이지 감시")

    def test_english_queue(self):
        self.assertEqual(self.classify("Todo backlog cleanup")[0], "정리·대기열")

    def test_publish_is_not_candidate(self):
        kind, is_cand, ratio, _ = self.classify("블로그 글 발행", "매일 글을 써서 발행한다")
        self.assertEqual(kind, "생성·발행")
        self.assertFalse(is_cand)
        self.assertEqual(ratio, 0.0)

    def test_english_publish_not_candidate(self):
        self.assertFalse(self.classify("Publish weekly post", "write and upload")[1])

    def test_weight_heavy(self):
        self.assertEqual(self.weight("업로드", "브라우저로 로그인 후 클릭, 스크린샷 저장"), 5.0)

    def test_weight_medium_api(self):
        self.assertEqual(self.weight("확인", "gog gmail messages search 로 확인"), 2.5)

    def test_weight_medium_long_body(self):
        self.assertEqual(self.weight("확인", "가" * 1300), 2.5)

    def test_weight_light(self):
        self.assertEqual(self.weight("메모 정리", "짧은 본문"), 1.0)

    def test_keyword_does_not_match_inside_word(self):
        # 'digit' 안의 'git' 을 동기화로 잘못 잡지 않는다
        self.assertNotEqual(self.classify("digit counter")[0], "동기화")


class TestInvariants(Base):
    def test_mixed_workspace(self):
        make_routine(self.root, "mail", title="고객 메일 회신", schedule="  - repeat: interval\n    every: 30m",
                     body="읽기 전용 메일 검색으로 새 문의 확인")
        make_routine(self.root, "publish", title="블로그 발행", schedule="  - repeat: daily\n    at: 07:00",
                     body="글을 써서 발행한다")
        make_routine(self.root, "sync", title="깃허브 동기화", schedule="  - repeat: interval\n    every: 2h",
                     body="커밋 푸시", check=True, runs_offsets_hours=[1, 5, 20])
        make_routine(self.root, "browser", title="콘솔 확인",
                     schedule="  - repeat: daily\n    at: 10:00",
                     body="브라우저로 로그인해 콘솔 스크린샷 버튼 클릭")
        make_routine(self.root, "paused", state="paused")

        payload = self.load()
        self.assertEqual(payload["total"], 4)
        self.assertEqual(payload["optimized"], 1)
        self.assertGreaterEqual(len(payload["candidates"]), 2)
        self.assertGreaterEqual(len(payload["heavy"]), 1)
        self.assertGreater(payload["simulator"]["total_daily_units"], 0)
        self.assertGreaterEqual(payload["simulator"]["max_save_units"], 0)
        for item in payload["simulator"]["all_items"]:
            self.assertGreaterEqual(item["daily_units"], 0)
            self.assertGreaterEqual(item["exec_rate"], 0)
            self.assertLessEqual(item["exec_rate"], 1)
            self.assertLessEqual(item["saved_units_if_opt"], item["daily_units"] + 0.01)
        # JSON 직렬화 가능해야 한다(화면이 그대로 받는다)
        json.dumps(payload, ensure_ascii=False)

    def test_candidates_sorted_by_impact(self):
        make_routine(self.root, "c1", title="메일 확인", schedule="  - repeat: interval\n    every: 30m")
        make_routine(self.root, "c2", title="메일 확인2", schedule="  - repeat: daily\n    at: 09:00")
        cands = self.load()["candidates"]
        self.assertGreaterEqual(cands[0]["saveMonthly"], cands[-1]["saveMonthly"])


class TestRealWorkspace(unittest.TestCase):
    """실제 워크스페이스(대표님 루틴)로도 500 없이 도는지 확인."""

    def test_real_workspace_if_present(self):
        root = "/workspace/scheduled-actions"
        if not os.path.isdir(root):
            self.skipTest("workspace 없음")
        payload = credit.api_load(root=root)
        self.assertGreater(payload["total"], 0)
        self.assertEqual(len(payload["history"]["days"]), 7)
        for item in payload["simulator"]["all_items"]:
            self.assertGreaterEqual(item["daily_units"], 0)
        json.dumps(payload, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
