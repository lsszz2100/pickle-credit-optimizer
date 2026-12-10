"""피클 루틴 크레딧 절약 진단기 · backend (app.py)

화면(index.html)이 부르는 /api/load 하나만 담당한다.
사용자의 워크스페이스에 있는 scheduled-actions 폴더를 실시간으로 읽어
"무료 사전 체크(check.sh)를 붙이면 크레딧을 아낄 수 있는 루틴"을 찾아 돌려준다.

읽는 것: action.md 앞부분(YAML), meta.json, runs/ 폴더 이름(실행 시각), check.sh 존재 여부.
읽지 않는 것: check.sh 내용, state/, logs — 즉 계정·토큰·개인 기록은 건드리지 않는다.

환경변수
  CREDIT_ACTIONS_DIR  스캔할 폴더 (기본 /workspace/scheduled-actions)
  CREDIT_TZ_OFFSET    시간대 오프셋 (기본 9 = 한국시간)
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone

import yaml
from flask import Flask, jsonify, send_from_directory

app = Flask(__name__)

ACTIONS_DIR = os.environ.get("CREDIT_ACTIONS_DIR") or "/workspace/scheduled-actions"
TZ_OFFSET = float(os.environ.get("CREDIT_TZ_OFFSET", "9"))
TZ = timezone(timedelta(hours=TZ_OFFSET))

# 피클이 스스로 돌리는 시스템 폴더 — 진단 대상이 아니다.
SYSTEM_FOLDERS = {"heartbeat", "explore-offer-review"}

# 이미 필터가 붙은 루틴이 몇 개인지 세는 기준: check.sh 가 있으면 '사전 체크 ON'.

# ---------------------------------------------------------------------------
# 1. action.md 파싱
# ---------------------------------------------------------------------------


def parse_frontmatter(text):
    """앞머리 --- ... --- 사이의 YAML과 본문을 나눈다."""
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    try:
        fm = yaml.safe_load(parts[1]) or {}
    except Exception:
        fm = {}
    if not isinstance(fm, dict):
        fm = {}
    sched = fm.get("schedule") or []
    if not isinstance(sched, list):
        sched = [sched]
    fm["schedule_list"] = sched
    return fm, parts[2]


def runs_per_day(sched_list):
    """스케줄 정의를 '하루 평균 실행 횟수'로 환산한다."""
    total = 0.0
    for item in sched_list:
        if not isinstance(item, dict):
            continue
        rep = str(item.get("repeat", "")).strip().lower()
        if rep == "daily":
            total += 1.0
        elif rep == "weekly":
            wd = item.get("weekday")
            if isinstance(wd, list):
                cnt = len(wd) or 1
            else:
                cnt = len([x for x in str(wd or "").split(",") if x.strip()]) or 1
            total += cnt / 7.0
        elif rep == "interval":
            val = str(item.get("every", "1h")).strip().lower()
            if val.endswith("m"):
                mins = max(1, int(re.sub(r"\D", "", val) or "60"))
                total += 1440.0 / mins
            elif val.endswith("h"):
                hrs = max(1, int(re.sub(r"\D", "", val) or "1"))
                total += 24.0 / hrs
        elif rep == "once":
            total += 1.0 / 30.0
    return total


def fixed_hours(sched_list):
    """고정 시각(daily/weekly) 루틴의 실행 시각을 뽑는다."""
    hours = []
    for item in sched_list:
        if not isinstance(item, dict):
            continue
        if str(item.get("repeat", "")).strip().lower() in ("daily", "weekly"):
            m = re.search(r"(\d{1,2}):(\d{2})", str(item.get("at", "")))
            if m:
                hours.append(int(m.group(1)) % 24)
    return hours


def parse_iso_dt(val):
    if not val:
        return None
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    except Exception:
        return None


def parse_run_folder_dt(name):
    # runs/ 폴더 이름: 20261209T225915Z
    try:
        return datetime.strptime(name, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 2. 루틴 성격 분류 — '무엇을 하는 루틴인가'를 제목·폴더·본문에서 읽는다
# ---------------------------------------------------------------------------

MAIL_KW = ["회신", "답장", "메일", "메일함", "수신", "inbox", "reply", "메일감시"]
WATCH_KW = [
    "공고", "공지", "모집", "정책", "이벤트", "가격", "재고", "품절",
    "빈자리", "취소표", "예약", "채용", "분쟁", "알림", "변동", "감시",
]
COLLECT_KW = ["수집", "스크랩", "크롤", "rss", "뉴스레터", "채널", "자료", "링크 모음", "아카이브"]
SYNC_KW = ["동기화", "백업", "미러", "sync", "커밋"]
QUEUE_KW = ["정리", "대기열", "미작성", "잔여", "재시도", "급한", "할일", "할 일", "미처리", "리뷰"]
PRODUCE_KW = [
    "발행", "업로드", "게시", "작성", "제작", "편집", "촬영", "응모", "초대",
    "선플", "홍보", "스톡", "브리핑", "리포트", "보고", "번역", "요약",
]
BROWSER_KW = [
    "browser_", "브라우저", "playwright", "클릭", "로그인", "스크린샷",
    "업로드", "콘솔", "admob", "play console", "캡차", "버튼", "웹뷰",
]
API_KW = ["gog ", "gh ", "curl ", "api", "python3", "wp-json", "rest", "readonly", "rss"]


def classify(title, folder, body):
    """(성격, 사전 체크 추천 가능?, 절약률, 처방 문구) 를 돌려준다."""
    low = f"{title} {folder}\n{body}".lower()

    if any(k in low for k in PRODUCE_KW):
        return "생성·발행", False, 0.0, ""
    for kind, kws, ratio, tip in (
        ("메일 감시", MAIL_KW, 0.75,
         "읽기 전용 메일 검색으로 직전 확인 이후 새 수신이 0건이면 exit 1 — AI를 깨우지 않고 0원으로 넘깁니다."),
        ("수집", COLLECT_KW, 0.75,
         "마지막 수집 ID·타임스탬프를 state에 두고 새 글이 없으면 exit 1 — 수집기가 조용히 잠듭니다."),
        ("동기화", SYNC_KW, 0.75,
         "원격 커밋 해시나 파일 수정 시각이 직전과 같으면 exit 1 — 바뀐 게 없으면 실행 자체를 열지 않습니다."),
        ("공고·페이지 감시", WATCH_KW, 0.7,
         "대상 페이지 해시(또는 목록 건수)를 직전 값과 비교해 같으면 exit 1 — 페이지가 그대로면 0원입니다."),
        ("정리·대기열", QUEUE_KW, 0.7,
         "처리할 대상(미작성·대기 파일)이 0건이면 exit 1 — 큐가 비면 브라우저도 열지 않습니다."),
    ):
        if any(k in low for k in kws):
            return kind, True, ratio, tip
    return "일반", False, 0.0, ""


def work_weight(title, folder, body):
    """한 번 실행할 때 드는 무게(상대 유닛). 브라우저 > API > 텍스트."""
    low = f"{title} {folder}\n{body}".lower()
    browser_hits = sum(1 for k in BROWSER_KW if k in low)
    api_hits = sum(1 for k in API_KW if k in low)
    if browser_hits >= 2:
        weight, tier = 5.0, "heavy"
    elif api_hits >= 1 or len(body) > 1200:
        weight, tier = 2.5, "medium"
    else:
        weight, tier = 1.0, "light"

    api_alt = ""
    if tier == "heavy":
        if any(k in low for k in ["블로그", "워드프레스", "티스토리", "발행"]):
            api_alt = "REST API·XML-RPC·마크다운 직발행으로 바꾸면 브라우저 대비 1회 소모가 크게 줄어듭니다(체감 약 75%)."
        elif any(k in low for k in ["메일", "회신", "감시", "수집", "자료"]):
            api_alt = "읽기 전용 메일·RSS 조회 스크립트 + check.sh 로 바꾸면 화면을 띄우지 않아도 됩니다(체감 약 85%)."
        elif any(k in low for k in ["유튜브", "쇼츠", "채널", "영상"]):
            api_alt = "조회는 API로, 업로드만 브라우저로 나누면 1회 소모가 줄어듭니다(체감 약 60%)."
        elif any(k in low for k in ["admob", "서치콘솔", "색인", "콘솔"]):
            api_alt = "Indexing API·AdMob API 직접 호출로 콘솔 화면 열기를 생략할 수 있습니다(체감 약 80%)."
        else:
            api_alt = "화면을 여는 대신 HTTP 요청·CLI 도구로 같은 정보를 받아오면 1회 소모가 크게 줄어듭니다."
    return weight, tier, api_alt


# ---------------------------------------------------------------------------
# 3. 스캔
# ---------------------------------------------------------------------------


def api_load():
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(TZ)
    seven_days_ago = now_utc - timedelta(days=7)

    day_keys = [(now_local - timedelta(days=i)).strftime("%m-%d") for i in range(6, -1, -1)]
    daily_ai = {k: 0 for k in day_keys}
    daily_saved = {k: 0 for k in day_keys}
    hourly_load = [0] * 24
    hourly_names = [[] for _ in range(24)]

    total_active = optimized = always_count = 0
    total_saved_30d = total_ai_30d = 0
    candidates, heavy, sim_items = [], [], []

    scan_ok = os.path.isdir(ACTIONS_DIR)
    if scan_ok:
        folders = [f for f in sorted(os.listdir(ACTIONS_DIR))
                   if os.path.isdir(os.path.join(ACTIONS_DIR, f)) and f not in SYSTEM_FOLDERS]
    else:
        folders = []

    for folder in folders:
        path = os.path.join(ACTIONS_DIR, folder)
        action_md = os.path.join(path, "action.md")
        if not os.path.exists(action_md):
            continue
        try:
            with open(action_md, "r", encoding="utf-8") as fh:
                text = fh.read()
        except Exception:
            continue

        fm, body = parse_frontmatter(text)
        meta = {}
        meta_path = os.path.join(path, "meta.json")
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
            except Exception:
                meta = {}
        if str(meta.get("state", "")).lower() == "paused":
            continue

        total_active += 1
        title = str(fm.get("title") or folder)
        sched = fm.get("schedule_list") or []
        per_day = runs_per_day(sched)
        monthly = max(1, round(per_day * 30))

        reg_dt = parse_iso_dt(meta.get("registered_at")) or parse_iso_dt(meta.get("created_at"))
        reg_dt = reg_dt or (now_utc - timedelta(days=7))

        runs_dir = os.path.join(path, "runs")
        run_dts = []
        if os.path.isdir(runs_dir):
            for name in os.listdir(runs_dir):
                dt = parse_run_folder_dt(name)
                if dt:
                    run_dts.append(dt)
        runs_total = len(run_dts)
        runs_7d = [dt for dt in run_dts if dt >= seven_days_ago]

        runs_by_day = {}
        for dt in runs_7d:
            key = dt.astimezone(TZ).strftime("%m-%d")
            if key in daily_ai:
                daily_ai[key] += 1
                runs_by_day[key] = runs_by_day.get(key, 0) + 1

        has_check = os.path.exists(os.path.join(path, "check.sh"))
        kind, is_cand, ratio, tip = classify(title, folder, body)
        weight, tier, api_alt = work_weight(title, folder, body)

        days_active = max(1.0, min(30.0, (now_utc - reg_dt).total_seconds() / 86400.0))
        theo_7d = per_day * min(7.0, days_active)
        theo_30d = per_day * days_active

        if has_check:
            optimized += 1
            if theo_7d >= 1.0:
                exec_rate = min(1.0, len(runs_7d) / theo_7d)
            elif theo_30d >= 1.0:
                exec_rate = min(1.0, runs_total / theo_30d)
            else:
                exec_rate = 0.25
            for key in day_keys:
                month, day = (int(x) for x in key.split("-"))
                day_dt = now_local.replace(month=month, day=day, hour=23, minute=59, second=0, microsecond=0)
                if day_dt >= reg_dt.astimezone(TZ):
                    daily_saved[key] += max(0, round(per_day - runs_by_day.get(key, 0)))
            total_saved_30d += max(0, round(theo_30d - runs_total))
        else:
            exec_rate = 1.0

        total_ai_30d += runs_total

        for hour in fixed_hours(sched):
            hourly_load[hour] += 1
            if len(hourly_names[hour]) < 6:
                hourly_names[hour].append(title)

        if tier == "heavy" and api_alt:
            heavy.append({
                "id": folder,
                "name": title,
                "runs_per_day": round(per_day, 2),
                "weight": weight,
                "monthly_units": round(per_day * 30 * exec_rate * weight, 1),
                "api_alt": api_alt,
            })

        if not has_check and is_cand:
            candidates.append({
                "id": folder,
                "name": title,
                "kind": kind,
                "sched": f"월 약 {monthly}회 · 누적 {runs_total}회 실행",
                "saveMonthly": max(5, round(monthly * ratio)),
                "tip": tip,
                "weight": weight,
            })
        elif not has_check:
            always_count += 1

        eff_daily = per_day * exec_rate
        potential_rate = 0.25 if (not has_check and is_cand) else exec_rate
        potential_weight = 1.5 if (tier == "heavy" and api_alt) else weight
        sim_items.append({
            "id": folder,
            "name": title,
            "kind": kind,
            "has_check": has_check,
            "is_cand": is_cand,
            "tier": tier,
            "weight": weight,
            "runs_per_day": round(per_day, 2),
            "exec_rate": round(exec_rate, 3),
            "daily_units": round(eff_daily * weight, 2),
            "saved_units_if_opt": round(eff_daily * weight - (per_day * potential_rate * potential_weight), 2),
        })

    candidates.sort(key=lambda x: (-x["saveMonthly"], x["name"]))
    heavy.sort(key=lambda x: (-x["monthly_units"], x["name"]))
    sim_items.sort(key=lambda x: (-x["daily_units"], x["name"]))

    peaks = sorted(
        [{"hour": h, "count": hourly_load[h], "names": hourly_names[h]} for h in range(24)
         if hourly_load[h] > 0],
        key=lambda x: (-x["count"], x["hour"]),
    )[:3]
    quiet = [h for h in range(6, 22) if hourly_load[h] == 0][:5]

    return {
        "scan": {
            "dir": ACTIONS_DIR,
            "ok": scan_ok,
            "checked_at": now_local.strftime("%Y-%m-%d %H:%M"),
            "mode": "live",
        },
        "total": total_active,
        "optimized": optimized,
        "candidates": candidates,
        "always_count": always_count,
        "history": {
            "days": [{"day": k, "ai": daily_ai[k], "saved": daily_saved[k]} for k in day_keys],
            "saved_30d": total_saved_30d,
            "ai_30d": total_ai_30d,
        },
        "timetable": {"hourly": hourly_load, "peaks": peaks, "quiet_hours": quiet},
        "heavy": heavy,
        "simulator": {
            "total_daily_units": round(sum(x["daily_units"] for x in sim_items), 1),
            "max_save_units": round(sum(max(0.0, x["saved_units_if_opt"]) for x in sim_items), 1),
            "all_items": sim_items,
        },
    }


@app.get("/api/load")
def api_load_route():
    try:
        return jsonify(api_load())
    except Exception as exc:  # 화면이 빈손으로 멈추지 않게
        return jsonify({"scan": {"dir": ACTIONS_DIR, "ok": False, "error": str(exc), "mode": "live"},
                        "total": 0, "optimized": 0, "candidates": [], "always_count": 0,
                        "history": {"days": [], "saved_30d": 0, "ai_30d": 0},
                        "timetable": {"hourly": [0] * 24, "peaks": [], "quiet_hours": []},
                        "heavy": [],
                        "simulator": {"total_daily_units": 0, "max_save_units": 0, "all_items": []}})


@app.get("/api/health")
def api_health():
    return jsonify({"ok": True, "dir": ACTIONS_DIR, "exists": os.path.isdir(ACTIONS_DIR)})


@app.get("/")
def index():
    """로컬에서 미리 볼 때: http://127.0.0.1:7860/ (피클 안에서는 화면이 따로 열린다)"""
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)), "index.html")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=7860)
