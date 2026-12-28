"""피클 루틴 크레딧 절약 진단기 · backend (app.py)

화면(index.html)이 부르는 /api/load 하나만 담당한다.
사용자의 워크스페이스에 있는 scheduled-actions 폴더를 실시간으로 읽어
"무료 사전 체크(check.sh)를 붙이면 크레딧을 아낄 수 있는 루틴"을 찾아 돌려준다.

읽는 것: action.md 앞부분(YAML) + 본문 길이, meta.json, runs/ 폴더 이름(실행 시각),
        check.sh 존재 여부.
읽지 않는 것: check.sh 내용, state/, 실행 로그 본문, 메일·계정·토큰.
바깥으로 보내는 요청 없음 — 모든 계산은 이 앱 안에서 끝난다.

환경변수
  CREDIT_ACTIONS_DIR  스캔할 폴더 (기본 /workspace/scheduled-actions)
  CREDIT_TZ_OFFSET    시간대 오프셋 (기본 9 = 한국시간)

설계 원칙
  · 어떤 입력이 와도 500으로 죽지 않는다 (루틴 하나가 깨져도 나머지는 계산).
  · 폴더 밖으로 나가는 심볼릭 링크는 읽지 않는다.
  · 스케줄은 dict 리스트·문자열·단일 문자열 어느 쪽이어도 해석한다.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
from datetime import date, datetime, timedelta, timezone

import yaml
from flask import Flask, Response, jsonify, request, send_from_directory

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ACTIONS_DIR = "/workspace/scheduled-actions"

# 피클이 스스로 돌리는 시스템 폴더 — 진단 대상이 아니다.
SYSTEM_FOLDERS = {"heartbeat", "explore-offer-review"}

MAX_ROUTINES = 500          # 비정상적으로 큰 폴더에서도 응답 시간을 지킨다
MAX_RUN_ENTRIES = 4000      # runs/ 안 항목 상한
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_META_BYTES = 1024 * 1024

# ---------------------------------------------------------------------------
# 0. 설정
# ---------------------------------------------------------------------------


def _tz_offset() -> float:
    raw = os.environ.get("CREDIT_TZ_OFFSET", "9")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 9.0
    return max(-12.0, min(14.0, value))


TZ = timezone(timedelta(hours=_tz_offset()))


def actions_dir() -> str:
    return os.environ.get("CREDIT_ACTIONS_DIR") or DEFAULT_ACTIONS_DIR


app = Flask(__name__)


# ---------------------------------------------------------------------------
# 1. 파일 읽기 (안전하게)
# ---------------------------------------------------------------------------


def _inside(root_real: str, path: str) -> bool:
    """path 의 실제 경로가 root_real 안에 있는가 (심볼릭 링크 탈출 차단)."""
    try:
        real = os.path.realpath(path)
        return os.path.commonpath([root_real, real]) == root_real
    except (OSError, ValueError):
        return False


def _read_text(path: str, limit: int = MAX_TEXT_BYTES) -> str:
    """UTF-8 → CP949 → 대체 문자 순으로 읽는다. 읽기 실패는 빈 문자열."""
    if os.path.islink(path):
        return ""
    try:
        with open(path, "rb") as fh:
            blob = fh.read(limit)
    except OSError:
        return ""
    for encoding in ("utf-8", "cp949", "euc-kr"):
        try:
            return blob.decode(encoding)
        except UnicodeDecodeError:
            continue
    return blob.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 2. 스케줄 해석 — dict 리스트 / 문자열 / 단일 문자열 모두
# ---------------------------------------------------------------------------

# repeat 값 동의어
_DAILY = {"daily", "day", "매일", "하루"}
_WEEKLY = {"weekly", "week", "주", "주간"}
_INTERVAL = {"interval", "every", "반복", "간격"}
_ONCE = {"once", "한번", "한 번", "단발"}

_WEEKDAY_WORD_RE = re.compile(
    r"\b(mon|tue|wed|thu|fri|sat|sun|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_WEEKDAY_CJK = set("월화수목금토일")


def _weekday_count(text) -> int:
    """'mon,wed' / '[0, 2]' / '월수' / 'weekly mon,wed' → 요일 수(최소 1)."""
    raw = str(text or "").strip()
    low = re.sub(r"^(weekly|week|주간|주)\s*", "", raw.lower())
    named = {m.group(1)[:3].lower() for m in _WEEKDAY_WORD_RE.finditer(low)}
    cjk = {ch for ch in low if ch in _WEEKDAY_CJK}
    numeric = set(re.findall(r"(?<![\d:])([0-6])(?![\d:])", low))
    count = len(named) + len(cjk) + len(numeric)
    return max(1, count)

_TIME_RE = re.compile(r"(?<!\d)(\d{1,2})(?:\s*[:시]\s*(?:\d{2})?(?::\d{2})?|(?=\s*,\s*\d{1,2}\s*[:시]))")
_INTERVAL_RE = re.compile(r"(\d+)\s*(m|min|mins|minute|minutes|분|h|hr|hrs|hour|hours|시간|d|day|days|일)?")
_DATE_RE = re.compile(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})")


def _hours_from_text(text: str) -> list:
    """'09:00', '9시 30분', '15:00:00', '09, 15:00' 에서 시(hour)를 뽑는다."""
    hours = []
    for match in _TIME_RE.finditer(text):
        hour = int(match.group(1))
        if 0 <= hour <= 23:
            hours.append(hour)
    return hours


def _interval_minutes(text: str) -> float:
    """'30m' '2h' '90' '1d' → 분 단위."""
    match = _INTERVAL_RE.search(text)
    if not match:
        return 60.0
    value = float(match.group(1))
    unit = (match.group(2) or "m").lower()
    if unit.startswith("m") or unit in ("분",):
        return value
    if unit.startswith("h") or unit in ("시간",):
        return value * 60
    if unit.startswith("d") or unit in ("일",):
        return value * 60 * 24
    return value


def parse_schedule_entry(entry) -> dict:
    """한 항목(dict 또는 문자열)을 {repeat, per_day, hours, date} 로 정규화."""
    info = {"repeat": "unknown", "per_day": 0.0, "hours": [], "date": None}

    if isinstance(entry, dict):
        repeat_raw = str(entry.get("repeat") or entry.get("every_type") or "").strip().lower()
        at_raw = entry.get("at") or entry.get("time") or entry.get("hour") or ""
        hours = _hours_from_text(str(at_raw)) if not isinstance(at_raw, list) else [
            h for item in at_raw for h in _hours_from_text(str(item))
        ]

        if repeat_raw in _INTERVAL:
            info["repeat"] = "interval"
            info["per_day"] = 1440.0 / max(1.0, _interval_minutes(str(entry.get("every") or entry.get("interval") or "1h")))
        elif repeat_raw in _WEEKLY:
            info["repeat"] = "weekly"
            count = _weekday_count(entry.get("weekday") or entry.get("days") or entry.get("day") or "1")
            info["per_day"] = count / 7.0
        elif repeat_raw in _ONCE:
            info["repeat"] = "once"
            info["per_day"] = 1.0 / 30.0
            match = _DATE_RE.search(str(entry.get("date") or entry.get("on") or entry.get("at") or ""))
            if match:
                info["date"] = match.group(0)
        elif repeat_raw in _DAILY:
            info["repeat"] = "daily"
            info["per_day"] = 1.0
        else:
            # repeat 키가 없거나 낯선 값 → 다른 단서로 추정
            if entry.get("every"):
                info["repeat"] = "interval"
                info["per_day"] = 1440.0 / max(1.0, _interval_minutes(str(entry.get("every"))))
            elif entry.get("weekday") or entry.get("days"):
                info["repeat"] = "weekly"
                info["per_day"] = _weekday_count(entry.get("weekday") or entry.get("days")) / 7.0
            elif entry.get("date"):
                info["repeat"] = "once"
                info["per_day"] = 1.0 / 30.0
            else:
                info["repeat"] = "daily"
                info["per_day"] = 1.0
            hours = hours or _hours_from_text(str(at_raw))
        info["hours"] = hours
        return info

    # 문자열 형태
    text = str(entry or "").strip().lower()
    if not text:
        return info
    hours = _hours_from_text(text)
    info["hours"] = hours

    if text.startswith(("every", "매", "interval", "repeat every")) or " every " in f" {text} ":
        info["repeat"] = "interval"
        tail = text.split("every", 1)[1] if "every" in text else text
        info["per_day"] = 1440.0 / max(1.0, _interval_minutes(tail))
        return info
    if text.startswith(("weekly", "주", "week")):
        info["repeat"] = "weekly"
        day_part = re.sub(r"\d{1,2}\s*[:시].*$", "", text)
        info["per_day"] = _weekday_count(day_part) / 7.0
        return info
    if text.startswith(("once", "한번", "한 번", "단발")):
        info["repeat"] = "once"
        info["per_day"] = 1.0 / 30.0
        match = _DATE_RE.search(text)
        if match:
            info["date"] = match.group(0)
        return info
    if text.startswith(("daily", "매일", "day")):
        info["repeat"] = "daily"
        info["per_day"] = 1.0
        return info

    # 숫자만 있으면 분 간격으로 본다 (예: "30")
    if re.fullmatch(r"\d+", text):
        info["repeat"] = "interval"
        info["per_day"] = 1440.0 / max(1.0, float(text))
        return info

    info["repeat"] = "unknown"
    return info


def normalize_schedule(raw) -> dict:
    """frontmatter 의 schedule(어떤 형태든) → 합산된 스케줄 정보."""
    if raw is None:
        entries = []
    elif isinstance(raw, list):
        entries = raw
    elif isinstance(raw, (str, int, float)):
        entries = [raw]
    elif isinstance(raw, dict):
        # {"daily": ["09:00"]} 같은 형태도 허용
        if any(key.lower() in _DAILY | _WEEKLY | _INTERVAL | _ONCE for key in raw.keys()):
            entries = []
            for key, value in raw.items():
                repeat = str(key).lower()
                if isinstance(value, list):
                    for item in value:
                        entries.append({"repeat": repeat, "at": item})
                else:
                    entries.append({"repeat": repeat, "at": value})
        else:
            entries = [raw]
    else:
        entries = []

    per_day = 0.0
    hours = []
    repeats = []
    once_dates = []
    for entry in entries[:20]:            # 한 루틴에 스케줄 항목이 20개를 넘는 경우는 없다
        try:
            info = parse_schedule_entry(entry)
        except Exception:
            continue
        per_day += max(0.0, float(info.get("per_day") or 0.0))
        hours.extend(info.get("hours") or [])
        if info.get("repeat") != "unknown":
            repeats.append(info["repeat"])
        if info.get("date"):
            once_dates.append(info["date"])

    per_day = min(per_day, 1440.0)        # 1분 간격보다 촘촘할 수는 없다
    return {
        "entries": len(entries),
        "per_day": per_day,
        "hours": sorted({h for h in hours if 0 <= h <= 23}),
        "repeats": repeats,
        "ok": bool(repeats) and per_day > 0,
        "once_dates": once_dates,
    }


# ---------------------------------------------------------------------------
# 3. 루틴 성격 분류 (한국어 + 영어)
# ---------------------------------------------------------------------------

MAIL_KW = [
    r"회신", r"답장", r"메일", r"메일함", r"수신", r"받은편지",
    r"\bmail", r"\bemail", r"\bgmail\b", r"\boutlook\b", r"\bimap\b",
    r"\binbox\b", r"\breply\b", r"\bunread\b",
]
COLLECT_KW = [
    r"수집", r"스크랩", r"크롤", r"뉴스레터", r"아카이브", r"피드",
    r"\brss\b", r"\bcollect", r"\bscrap", r"\bcrawl", r"\bdigest\b", r"\bfeed\b",
]
SYNC_KW = [
    r"동기화", r"백업", r"미러",
    r"\bsync\b", r"\bbackup\b", r"\bgit\b", r"\bcommit\b", r"\bpush\b", r"\bpull\b", r"\bmirror\b",
]
QUEUE_KW = [
    r"정리", r"대기열", r"미작성", r"잔여", r"재시도", r"미처리", r"리뷰", r"할\s*일", r"큐",
    r"\bqueue\b", r"\bcleanup\b", r"\bclean\b", r"\btodo\b", r"\bto-do\b", r"\bretry\b", r"\breview\b", r"\bbacklog\b",
]
WATCH_KW = [
    r"공고", r"공지", r"모집", r"정책", r"이벤트", r"가격", r"재고", r"품절", r"빈자리",
    r"취소표", r"예약", r"채용", r"분쟁", r"알림", r"변동", r"감시", r"확인",
    r"지원금", r"바우처", r"공모", r"지원사업", r"앰배서더", r"나라장터", r"퀴즈",
    r"\bmonitor", r"\bwatch", r"\bcheck\b", r"\bscrape", r"\bcrawl", r"\btrack\b",
    r"\bprice\b", r"\bstock\b", r"\bnotice\b", r"\balert\b",
]
PRODUCE_KW = [
    r"발행", r"업로드", r"게시", r"작성", r"제작", r"편집", r"촬영", r"응모", r"초대", r"1촌",
    r"선플", r"홍보", r"스톡", r"브리핑", r"리포트", r"번역", r"소진", r"서브계정", r"서치콘솔",
    r"후기[\s-]?홍보", r"리뷰\s*작성", r"등록", r"제출",
    r"\bpublish", r"\bpost\b", r"\bupload\b", r"\bwrite\b", r"\bedit\b", r"\brender\b", r"\bgenerate\b",
]
BROWSER_KW = [
    r"browser_", r"브라우저", r"playwright", r"클릭", r"로그인", r"스크린샷", r"콘솔", r"업로드",
    r"admob", r"play console", r"캡차", r"버튼", r"셀레니움", r"웹뷰", r"studio",
    r"\bclick\b", r"\bscreenshot", r"\bconsole\b", r"\bheadless\b", r"\bbrowser\b", r"\bselenium\b",
]
API_KW = [
    r"gog\s", r"gh\s", r"curl\s", r"\bapi\b", r"python3", r"wp-json", r"\brest\b",
    r"\brss\b", r"readonly", r"\bcli\b", r"\bwebhook\b",
]

_CATEGORIES = [
    ("메일 감시", MAIL_KW, 0.75,
     "읽기 전용 메일 검색으로 직전 확인 이후 새 수신이 0건이면 exit 1 — AI를 깨우지 않고 0원으로 넘깁니다."),
    ("수집", COLLECT_KW, 0.75,
     "마지막 수집 ID·타임스탬프를 state에 두고 새 글이 없으면 exit 1 — 수집기가 조용히 잠듭니다."),
    ("동기화", SYNC_KW, 0.75,
     "원격 커밋 해시나 파일 수정 시각이 직전과 같으면 exit 1 — 바뀐 게 없으면 실행 자체를 열지 않습니다."),
    ("공고·페이지 감시", WATCH_KW, 0.70,
     "대상 페이지 해시(또는 목록 건수)를 직전 값과 비교해 같으면 exit 1 — 페이지가 그대로면 0원입니다."),
    ("정리·대기열", QUEUE_KW, 0.70,
     "처리할 대상(미작성·대기 파일)이 0건이면 exit 1 — 큐가 비면 브라우저도 열지 않습니다."),
]


def _compile(patterns):
    return [re.compile(p, re.IGNORECASE) for p in patterns]


_CATEGORIES_C = [(name, _compile(kws), ratio, tip) for name, kws, ratio, tip in _CATEGORIES]
_PRODUCE_C = _compile(PRODUCE_KW)
_BROWSER_C = _compile(BROWSER_KW)
_API_C = _compile(API_KW)

# 제목만으로 성격이 안 밝혀질 때 본문에서 찾는 '대상이 분명한' 단서만.
# ("확인"·"메일"·"감시" 같은 흔한 단어는 본문에 넣지 않는다 — 거의 모든 루틴에 나온다)
BODY_HINTS = [
    ("메일 감시", [r"회신", r"답장", r"메일함", r"받은편지", r"\binbox\b", r"\breply\b"], 0.75,
     "읽기 전용 메일 검색으로 직전 확인 이후 새 수신이 0건이면 exit 1 — AI를 깨우지 않고 0원으로 넘깁니다."),
    ("수집", [r"수집", r"스크랩", r"\brss\b", r"\bcrawl\b", r"\bdigest\b", r"\bfeed\b"], 0.75,
     "마지막 수집 ID·타임스탬프를 state에 두고 새 글이 없으면 exit 1 — 수집기가 조용히 잠듭니다."),
    ("동기화", [r"동기화", r"백업", r"\bsync\b", r"\bbackup\b", r"\bcommit\b"], 0.75,
     "원격 커밋 해시나 파일 수정 시각이 직전과 같으면 exit 1 — 바뀐 게 없으면 실행 자체를 열지 않습니다."),
    ("정리·대기열", [r"대기열", r"미작성", r"\bqueue\b", r"\bbacklog\b", r"\btodo\b", r"\bcleanup\b"], 0.70,
     "처리할 대상(미작성·대기 파일)이 0건이면 exit 1 — 큐가 비면 브라우저도 열지 않습니다."),
]
_BODY_HINTS_C = [(name, _compile(p), ratio, tip) for name, p, ratio, tip in BODY_HINTS]


def _count(patterns, text: str) -> int:
    return sum(1 for pattern in patterns if pattern.search(text))


def classify(title: str, folder: str, body: str) -> tuple:
    """(성격, 사전 체크 추천 가능?, 절약률, 처방 문구)

    판단은 제목·폴더를 먼저 본다. 본문은 제목만으로 애매할 때만 보조로 쓴다.
    (본문에는 "보고한다" 같은 문장이 흔해서 제목보다 신뢰도가 낮다.)
    """
    head = f"{title} {folder}".lower()
    if _count(_PRODUCE_C, head) > 0:
        return "생성·발행", False, 0.0, ""
    for name, patterns, ratio, tip in _CATEGORIES_C:
        if _count(patterns, head) > 0:
            return name, True, ratio, tip

    low = f"{title} {folder}\n{body}".lower()
    for name, patterns, ratio, tip in _BODY_HINTS_C:
        if _count(patterns, low) > 0:
            return name, True, ratio, tip
    return "일반", False, 0.0, ""


def work_weight(title: str, folder: str, body: str) -> tuple:
    """한 번 실행할 때 드는 상대 무게. 브라우저(5x) > API·긴 작업(2.5x) > 텍스트(1x)."""
    low = f"{title} {folder}\n{body}".lower()
    browser_hits = _count(_BROWSER_C, low)
    api_hits = _count(_API_C, low)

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
# 4. frontmatter / 메타 읽기
# ---------------------------------------------------------------------------


def parse_frontmatter(text: str) -> dict:
    """'---' 블록의 YAML을 읽는다. 깨져 있어도 예외 없이 dict를 돌려준다."""
    result = {"title": "", "schedule_raw": None, "state": "", "body": text, "parse_ok": False}
    if not text.startswith("---"):
        return result
    parts = text.split("---", 2)
    if len(parts) < 3:
        return result
    head, body = parts[1], parts[2]
    result["body"] = body

    data = None
    try:
        data = yaml.safe_load(head)
    except Exception:
        data = None

    if not isinstance(data, dict):
        # YAML이 깨진 경우: 필요한 두 줄만 정규식으로 줍는다.
        title_match = re.search(r"^\s*title\s*:\s*(.+)$", head, re.MULTILINE)
        if title_match:
            result["title"] = title_match.group(1).strip().strip('"').strip("'")
        sched_lines = re.findall(r"^\s*-\s*(.+)$", head, re.MULTILINE)
        if sched_lines:
            result["schedule_raw"] = [line.strip().strip('"').strip("'") for line in sched_lines]
        state_match = re.search(r"^\s*state\s*:\s*(.+)$", head, re.MULTILINE)
        if state_match:
            result["state"] = state_match.group(1).strip().strip('"').strip("'")
        return result

    result["parse_ok"] = True
    result["title"] = str(data.get("title") or "").strip()
    result["state"] = str(data.get("state") or "").strip().lower()
    schedule = data.get("schedule")
    if schedule is None:
        # schedule 키 없이 at/every/weekday/date만 있는 경우도 받아 준다.
        leftovers = {k: data.get(k) for k in ("at", "every", "weekday", "days", "date", "time") if data.get(k)}
        schedule = leftovers or None
    result["schedule_raw"] = schedule
    return result


def read_meta(path: str) -> dict:
    raw = _read_text(path, MAX_META_BYTES)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def parse_iso_dt(value):
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except Exception:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def parse_run_folder(name: str):
    """runs/20261209T225915Z → datetime(UTC). 다른 이름은 None."""
    match = re.fullmatch(r"(\d{8})T(\d{6})Z?", name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 5. 스캔
# ---------------------------------------------------------------------------


def list_routine_folders(root: str) -> list:
    """스캔 대상 폴더 이름 목록 (심볼릭 링크·시스템 폴더 제외)."""
    root_real = os.path.realpath(root)
    names = []
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    for name in entries:
        if name in SYSTEM_FOLDERS or name.startswith("."):
            continue
        path = os.path.join(root, name)
        if os.path.islink(path) or not os.path.isdir(path):
            continue
        if not _inside(root_real, path):
            continue
        names.append(name)
        if len(names) >= MAX_ROUTINES:
            break
    return names


def scan_routine(path: str) -> dict:
    """루틴 하나를 분석. 실패하면 예외를 올리고 호출 쪽에서 건너뛴다."""
    action_md = os.path.join(path, "action.md")
    if not os.path.isfile(action_md) or os.path.islink(action_md):
        return {"skip": "no-action"}
    text = _read_text(action_md)
    fm = parse_frontmatter(text) if text else {"title": "", "schedule_raw": None, "state": "", "body": "", "parse_ok": False}

    meta = read_meta(os.path.join(path, "meta.json"))
    state = (fm.get("state") or str(meta.get("state") or "")).strip().lower()
    if state in ("paused", "disabled", "stopped", "inactive"):
        return {"skip": "paused"}

    folder = os.path.basename(path)
    title = str(fm.get("title") or "").strip() or folder
    schedule = normalize_schedule(fm.get("schedule_raw"))

    reg = parse_iso_dt(meta.get("registered_at")) or parse_iso_dt(meta.get("created_at"))
    runs_dir = os.path.join(path, "runs")
    run_dts = []
    if os.path.isdir(runs_dir) and not os.path.islink(runs_dir):
        try:
            run_names = os.listdir(runs_dir)[:MAX_RUN_ENTRIES]
        except OSError:
            run_names = []
        for name in run_names:
            dt = parse_run_folder(name)
            if dt:
                run_dts.append(dt)
    has_check = os.path.exists(os.path.join(path, "check.sh"))

    next_run_dt = parse_iso_dt(meta.get("next_run_at"))
    try:
        fail_cnt = int(meta.get("check_fail_count") or 0)
    except (TypeError, ValueError):
        fail_cnt = 0

    return {
        "skip": None,
        "folder": folder,
        "title": title,
        "body": fm.get("body") or "",
        "per_day": schedule["per_day"],
        "hours": schedule["hours"],
        "schedule_ok": schedule["ok"],
        "reg": reg,
        "next_run": next_run_dt,
        "fail_cnt": fail_cnt,
        "run_dts": run_dts,
        "has_check": has_check,
    }


def build_health(data: dict) -> dict:
    def mapping(value):
        return value if isinstance(value, dict) else {}

    def rows(value):
        return value if isinstance(value, list) else []

    def count(value):
        if type(value) in (int, float) and 0 <= value <= 2**53 - 1 and int(value) == value:
            return int(value)
        return 0

    data = mapping(data)
    total = count(data.get("total"))
    optimized = min(total, count(data.get("optimized")))
    history = mapping(data.get("history"))
    saved = count(history.get("saved_30d"))
    runs = saved + count(history.get("ai_30d"))
    peaks = rows(mapping(data.get("timetable")).get("peaks"))
    peak = count(mapping(peaks[0]).get("count")) if peaks else 0
    cleanup = len(rows(data.get("stale"))) + sum(
        mapping(r).get("level") == "high" for r in rows(data.get("risks"))
    )
    frequent = len(rows(data.get("frequent")))
    factors, tips = [], {}

    def remaining(n):
        return max(0, 15 - 5 * n)

    def add(key, label, points, maximum, detail, tip):
        factors.append({"id": key, "label": label, "points": points if total else 0,
                        "max": maximum, "detail": detail})
        tips[key] = tip

    add("coverage", "체크 커버리지", round(30 * optimized / total) if total else 0, 30,
        f"{total}개 중 {optimized}개 적용", "사전 체크가 없는 루틴부터 살펴보세요.")
    add("defense", "방어율", round(25 * saved / runs) if runs else 0, 25,
        f"최근 30일 {runs}회 중 {saved}회 방어" if runs else "최근 30일 실행 기록 없음",
        "변경이 없을 때 AI 호출을 건너뛰도록 설정해 보세요." if runs else "실행 기록이 쌓이면 방어율을 확인해 보세요.")
    add("spread", "몰림 분산", 15 if not peak else 12 if peak <= 2 else 8 if peak <= 4 else 4, 15,
        f"가장 붐비는 시간대 {peak}개", "같은 시간에 몰린 루틴을 한산한 시간대로 옮겨 보세요.")
    add("cleanup", "정리 상태", remaining(cleanup), 15,
        f"정리 대상과 고위험 경고 {cleanup}건", "정리 대상 루틴과 고위험 경고를 확인하세요.")
    add("frequency", "잦은 실행 관리", remaining(frequent), 15,
        f"잦은 실행 {frequent}개", "자주 실행하는 루틴의 간격을 늘려 보세요.")

    score = sum(f["points"] for f in factors)
    grade = next(g for limit, g in [(90, "S"), (75, "A"), (60, "B"), (40, "C"), (0, "D")] if score >= limit)
    weakest = min(factors, key=lambda f: f["points"] / f["max"])
    headline = f"{weakest['label']} 항목부터 개선해 보세요."
    tip = tips[weakest["id"]]
    if not total:
        headline, tip = "진단할 활성 루틴이 없어요.", "루틴을 추가하고 다시 진단해 보세요."
    elif score == 100:
        headline, tip = "다섯 항목 모두 만점이에요!", "지금처럼 주기적으로 실행 기록을 확인하세요."
    return {"score": score, "grade": grade, "headline": headline, "factors": factors, "top_tip": tip}


def api_load(now=None, root=None) -> dict:
    now_utc = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    now_local = now_utc.astimezone(TZ)
    today = now_local.date()

    days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    day_keys = [d.strftime("%m-%d") for d in days]
    daily_ai = {key: 0 for key in day_keys}
    daily_saved = {key: 0 for key in day_keys}
    key_by_date = {d.isoformat(): d.strftime("%m-%d") for d in days}

    hourly = [0] * 24
    hourly_names = [[] for _ in range(24)]

    total = optimized = always = 0
    saved_30d = ai_30d = 0
    candidates, heavy, items, skipped = [], [], [], []
    stale_routines, frequent_tips, risk_alerts = [], [], []

    root = root or actions_dir()
    root_ok = os.path.isdir(root)
    folders = list_routine_folders(root) if root_ok else []

    for folder in folders:
        path = os.path.join(root, folder)
        try:
            info = scan_routine(path)
        except Exception:
            skipped.append({"name": folder, "reason": "읽지 못함"})
            continue
        if info.get("skip") == "paused":
            skipped.append({"name": folder, "reason": "일시정지"})
            stale_routines.append({
                "id": folder,
                "name": folder,
                "reason": "일시정지(paused) 상태로 남아 있습니다. 더 쓰지 않으면 삭제해 정리할 수 있어요.",
                "badge": "일시정지",
            })
            continue
        if info.get("skip") == "no-action":
            skipped.append({"name": folder, "reason": "action.md 없음"})
            continue

        total += 1
        title = info["title"]
        per_day = float(info["per_day"] or 0.0)
        monthly = max(1, round(per_day * 30)) if per_day > 0 else 0
        reg = info["reg"] or (now_utc - timedelta(days=7))
        days_active = max(1.0, min(30.0, (now_utc - reg).total_seconds() / 86400.0))

        run_dts = info["run_dts"]
        runs_total = len(run_dts)
        recent = [dt for dt in run_dts if dt >= now_utc - timedelta(days=7)]
        runs_by_date = {}
        for dt in recent:
            key = dt.astimezone(TZ).date().isoformat()
            if key in key_by_date:
                daily_ai[key_by_date[key]] += 1
                runs_by_date[key] = runs_by_date.get(key, 0) + 1

        has_check = info["has_check"]
        kind, is_cand, ratio, tip = classify(title, folder, info["body"])
        weight, tier, api_alt = work_weight(title, folder, info["body"])

        theo_7d = per_day * min(7.0, days_active)
        theo_30d = per_day * days_active
        if has_check:
            optimized += 1
            if theo_7d >= 0.5:
                exec_rate = len(recent) / theo_7d
            elif theo_30d >= 0.5:
                exec_rate = runs_total / theo_30d
            else:
                exec_rate = 0.25
            exec_rate = max(0.0, min(1.0, exec_rate))

            reg_date = reg.astimezone(TZ).date()
            for day in days:
                if day < reg_date:
                    continue                     # 등록 전 날짜는 계산에서 뺀다
                actual = runs_by_date.get(day.isoformat(), 0)
                daily_saved[day.strftime("%m-%d")] += max(0, round(per_day - actual))
            saved_30d += max(0, round(theo_30d - runs_total))
        else:
            exec_rate = 1.0 if per_day > 0 else 0.0

        ai_30d += runs_total

        for hour in info["hours"]:
            hourly[hour] += 1
            if len(hourly_names[hour]) < 6:
                hourly_names[hour].append(title)

        if tier == "heavy" and api_alt:
            heavy.append({
                "id": folder,
                "name": title,
                "kind": kind,
                "runs_per_day": round(per_day, 2),
                "weight": weight,
                "monthly_units": round(per_day * 30 * exec_rate * weight, 1),
                "api_alt": api_alt,
            })

        if not has_check and is_cand and per_day > 0:
            candidates.append({
                "id": folder,
                "name": title,
                "kind": kind,
                "sched": f"월 약 {monthly:,}회 · 누적 {runs_total:,}회 실행",
                "saveMonthly": max(5, round(monthly * ratio)),
                "tip": tip,
                "weight": weight,
            })
        elif not has_check:
            always += 1

        eff_daily = per_day * exec_rate
        potential_rate = 0.25 if (not has_check and is_cand) else exec_rate
        potential_weight = 1.5 if (tier == "heavy" and api_alt) else weight
        daily_units = eff_daily * weight
        items.append({
            "id": folder,
            "name": title,
            "kind": kind,
            "has_check": has_check,
            "is_cand": is_cand,
            "tier": tier,
            "weight": weight,
            "runs_per_day": round(per_day, 2),
            "exec_rate": round(exec_rate, 3),
            "daily_units": round(daily_units, 2),
            "saved_units_if_opt": round(daily_units - (per_day * potential_rate * potential_weight), 2),
            "schedule_ok": info["schedule_ok"],
        })

        # 1) 안 도는/멈춘 루틴 정리 추천
        next_run = info.get("next_run")
        if next_run and next_run < now_utc - timedelta(hours=3):
            stale_routines.append({
                "id": folder,
                "name": title,
                "reason": "예정 시각이 과거에 멈춰 실행되지 않고 있습니다. 복구하거나 삭제를 권장해요.",
                "badge": "예약 멈춤",
            })
        elif days_active >= 14.0 and runs_total == 0 and not has_check:
            stale_routines.append({
                "id": folder,
                "name": title,
                "reason": "등록 후 2주 이상 한 번도 실행되지 않았습니다. 필요 여부를 점검해 보세요.",
                "badge": "미실행",
            })

        # 2) 자주 도는 루틴 추가 절약 팁
        if per_day >= 4.0 and exec_rate >= 0.3:
            save_u = round(daily_units * 0.5, 1)
            frequent_tips.append({
                "id": folder,
                "name": title,
                "per_day": round(per_day, 1),
                "save_units": save_u,
                "tip": f"하루 약 {round(per_day, 1)}회 실제 깨어납니다. 주기를 2배로 넓히거나 모아서 한 번에 처리하면 일 {save_u} 유닛을 더 아낄 수 있어요.",
            })

        # 3) 위험성 / 오류 경보
        fail_cnt = info.get("fail_cnt", 0)
        if fail_cnt > 0:
            risk_alerts.append({
                "id": folder,
                "name": title,
                "level": "high",
                "badge": f"체크 오류 {fail_cnt}회",
                "reason": "check.sh 사전 체크가 연속 실패해 루틴이 누락되거나 비정상 동작할 위험이 있습니다.",
            })
        elif per_day >= 24.0 and not has_check:
            risk_alerts.append({
                "id": folder,
                "name": title,
                "level": "high",
                "badge": "크레딧 급감 위험",
                "reason": f"하루 {round(per_day)}회 실행되지만 check.sh가 없어 매번 AI를 호출합니다.",
            })
        else:
            body_low = (info.get("body") or "").lower()
            if any(rk in body_low for rk in ("출석체크", "매크로", "자동응모", "대량 발송", "대량 댓글")):
                risk_alerts.append({
                    "id": folder,
                    "name": title,
                    "level": "warn",
                    "badge": "계정 보호 주의",
                    "reason": "외부 플랫폼의 자동화 제한 정책에 걸릴 수 있는 동작이 포함돼 있습니다. 빈도·약관을 점검하세요.",
                })

    candidates.sort(key=lambda x: (-x["saveMonthly"] * x["weight"], x["name"]))
    heavy.sort(key=lambda x: (-x["monthly_units"], x["name"]))
    items.sort(key=lambda x: (-x["daily_units"], x["name"]))
    frequent_tips.sort(key=lambda x: (-x["save_units"], x["name"]))
    risk_alerts.sort(key=lambda x: (0 if x["level"] == "high" else 1, x["name"]))

    peaks = sorted(
        ({"hour": h, "count": hourly[h], "names": hourly_names[h]} for h in range(24) if hourly[h] > 0),
        key=lambda x: (-x["count"], x["hour"]),
    )[:3]
    quiet = [h for h in range(6, 22) if hourly[h] == 0][:5]

    result = {
        "scan": {
            "dir": root,
            "ok": root_ok,
            "mode": "live",
            "checked_at": now_local.strftime("%Y-%m-%d %H:%M"),
            "routines": total,
            "skipped": skipped[:10],
        },
        "total": total,
        "optimized": optimized,
        "candidates": candidates,
        "always_count": always,
        "history": {
            "days": [{"day": key, "ai": daily_ai[key], "saved": daily_saved[key]} for key in day_keys],
            "saved_30d": saved_30d,
            "ai_30d": ai_30d,
        },
        "timetable": {"hourly": hourly, "peaks": peaks, "quiet_hours": quiet},
        "heavy": heavy,
        "stale": stale_routines,
        "frequent": frequent_tips,
        "risks": risk_alerts,
        "simulator": {
            "total_daily_units": round(sum(x["daily_units"] for x in items), 1),
            "max_save_units": round(sum(max(0.0, x["saved_units_if_opt"]) for x in items), 1),
            "all_items": items,
        },
    }
    result["health"] = build_health(result)
    result["scenarios"] = build_scenarios(result)
    return result


def empty_payload(root=None, error: bool = False) -> dict:
    root = root or actions_dir()
    result = {
        "scan": {
            "dir": root,
            "ok": False if error else os.path.isdir(root),
            "mode": "live",
            "checked_at": datetime.now(timezone.utc).astimezone(TZ).strftime("%Y-%m-%d %H:%M"),
            "routines": 0,
            "skipped": [],
        },
        "total": 0,
        "optimized": 0,
        "candidates": [],
        "always_count": 0,
        "history": {"days": [], "saved_30d": 0, "ai_30d": 0},
        "timetable": {"hourly": [0] * 24, "peaks": [], "quiet_hours": []},
        "heavy": [],
        "stale": [],
        "frequent": [],
        "risks": [],
        "scenarios": [],
        "simulator": {"total_daily_units": 0, "max_save_units": 0, "all_items": []},
    }
    result["health"] = build_health(result)
    return result


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    # Leave headroom for aggregation, percentages and CSV cell length.
    return n if 0 <= n < 1e100 and not isinstance(value, bool) else 0


def _items(data):
    sim = data.get("simulator") if isinstance(data, dict) else None
    rows = sim.get("all_items") if isinstance(sim, dict) else None
    return [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else []


def _rounded(value, places=0):
    scale = 10 ** places
    result = math.floor(value * scale + 0.5 + 1e-9)
    return result / scale if places else result


def build_scenarios(data: dict) -> list[dict]:
    items = _items(data)
    current = sum(_number(x.get("daily_units")) for x in items)
    moves = [(_number(x.get("saved_units_if_opt")), x) for x in items]
    moves.sort(key=lambda pair: -pair[0])
    presets = [
        ("current", "현재 그대로", "지금의 실행 방식을 유지합니다.", lambda x: False),
        ("candidates", "추천 루틴 최적화", "사전 체크가 없는 추천 루틴에 적용합니다.",
         lambda x: not x.get("has_check") and x.get("is_cand")),
        ("browser", "고비용 루틴부터", "고비용 또는 무게 5 이상인 루틴에 적용합니다.",
         lambda x: x.get("tier") == "heavy" or _number(x.get("weight")) >= 5),
        ("all", "가능한 전부 적용", "절약 가능한 모든 루틴에 적용합니다.", lambda x: True),
    ]
    result = []
    for key, title, desc, matches in presets:
        selected = [(n, x) for n, x in moves if n and matches(x)]
        saved = sum(n for n, _ in selected)
        after = _rounded(max(0, current - saved), 2)
        result.append({
            "id": key, "title": title, "desc": desc,
            "daily_units": _rounded(after, 1), "saved_units": _rounded(saved, 1),
            "saved_pct": _rounded(saved * 100 / current) if current else 0,
            "life": _rounded(current / after, 2) if after else None,
            "monthly_saved": _rounded(saved * 30, 1), "routines": len(selected),
            "top_moves": [str(x.get("name") or "") for _, x in selected[:3]],
        })
    return result


def _export_text(value):
    text = str(value)
    text = re.sub(r"(?i)(?<![\w/])(?:[a-z]:[\\/]|/(?!/))\S+", "[path]", text)
    assignment = r"\b(?:(?i:\w*(?:token|secret|password|api_?key))\s*[:=]|[A-Z_][A-Z_0-9]*\s*=)\s*\S+"
    return re.sub(assignment, "[hidden]", text)


def build_report_json(data: dict) -> str:
    private = re.compile(r"^(dir|env|environ|environment|path)$|token|secret|password|api_?key", re.I)

    def clean(value):
        if isinstance(value, dict):
            return {_export_text(k): clean(v) for k, v in value.items() if not private.search(str(k))}
        if isinstance(value, list):
            return [clean(v) for v in value]
        if value is None or isinstance(value, (int, float)):
            return value
        return _export_text(value)

    report = clean(data)
    report["health"] = build_health(data)
    if "scenarios" not in report:
        report["scenarios"] = build_scenarios(report)
    return json.dumps(report, ensure_ascii=False, indent=2, default=str)


def build_report_csv(data: dict) -> str:
    def cell(value):
        text = _export_text(value or "")
        if text.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
            text = "'" + text
        return text[:200]

    out = io.StringIO(newline="")
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(["루틴명", "성격", "사전체크", "작업무게", "하루실행", "실측실행률(%)",
                     "일일유닛", "최적화시절약유닛", "권장단계"])
    for x in sorted(_items(data), key=lambda row: -_number(row.get("daily_units"))):
        checked = x.get("has_check")
        stage = ("check.sh 적용됨" if checked else "고비용" if x.get("tier") == "heavy"
                 else "후보" if x.get("is_cand") else "일반")
        writer.writerow([cell(x.get("name")), cell(x.get("kind")), "Y" if checked else "N",
                         _number(x.get("weight")), _number(x.get("runs_per_day")),
                         _rounded(_number(x.get("exec_rate")) * 100), _number(x.get("daily_units")),
                         _number(x.get("saved_units_if_opt")), stage])
    return out.getvalue()


def _md_text(value) -> str:
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", str(value if value is not None else ""))[:100]
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\|\[\]`*_~])", r"\\\1", text)


def build_report(data: dict) -> str:
    data = data or {}
    scan = data.get("scan") or {}
    history = data.get("history") or {}
    timetable = data.get("timetable") or {}
    simulator = data.get("simulator") or {}
    lines = [
        "# 피클 루틴 크레딧 절약 진단 리포트", "",
        f"- 진단 시각 {_md_text(scan.get('checked_at') or '없음')}",
        f"- 스캔 루틴 {_md_text(data.get('total', scan.get('routines', 0)))}개",
        f"- 사전 체크 적용 {_md_text(data.get('optimized', 0))}개",
        f"- 최근 30일 무료 방어 {_md_text(history.get('saved_30d', 0))}회",
        f"- 최근 30일 실제 AI 실행 {_md_text(history.get('ai_30d', 0))}회",
    ]
    if scan.get("ok") is False:
        lines.append("- 루틴 폴더를 스캔하지 못했습니다.")

    def section(title, rows):
        lines.extend(["", f"## {title}", ""])
        lines.extend(rows or ["- 없음"])

    def table(title, items, headers, keys):
        rows = []
        if items:
            rows = [f"| {headers} |", "|" + " --- |" * len(keys)]
            for item in items:
                cells = (_md_text(item.get(key, "")) for key in keys)
                rows.append("| " + " | ".join(cells) + " |")
        section(title, rows)

    health = build_health(data)
    section("루틴 건강 점수", [
        f"- {health['score']}/100점 · {_md_text(health['grade'])}등급",
        f"- {_md_text(health['headline'])}",
        *(f"- {_md_text(f['label'])} {f['points']}/{f['max']}" for f in health["factors"]),
        f"- 추천 {_md_text(health['top_tip'])}",
    ])

    table("우선 도입 추천", data.get("candidates"), "루틴명 | 성격 | 예상 월 절약(회) | 처방",
          ("name", "kind", "saveMonthly", "tip"))
    table("고비용 브라우저 루틴 (API 전환)", data.get("heavy"), "루틴명 | 월 유닛 | API 대안",
          ("name", "monthly_units", "api_alt"))
    table("위험성 · 오류 경고", data.get("risks"), "루틴명 | 경고 | 사유", ("name", "badge", "reason"))
    table("안 도는 루틴 정리", data.get("stale"), "루틴명 | 상태 | 사유", ("name", "badge", "reason"))
    table("자주 도는 루틴 추가 절약", data.get("frequent"), "루틴명 | 일 절약 유닛 | 처방",
          ("name", "save_units", "tip"))
    table("7일 방어 히스토리", history.get("days"), "날짜 | 무료 방어 | 실제 AI 실행",
          ("day", "saved", "ai"))

    hours = []
    peaks = [f"{_md_text(p.get('hour'))}시({_md_text(p.get('count'))}개)"
             for p in timetable.get("peaks") or []]
    if peaks:
        hours.append("- 혼잡 시간대 " + ", ".join(peaks))
    if timetable.get("quiet_hours"):
        hours.append("- 여유 시간대 " + ", ".join(f"{_md_text(h)}시" for h in timetable["quiet_hours"]))
    section("24시간 몰림", hours)
    section("시뮬레이터 요약", [
        f"- {label} {_md_text(simulator[key])} 유닛"
        for key, label in (("total_daily_units", "일일 소모"), ("max_save_units", "일일 최대 절약"))
        if key in simulator
    ])
    section("시나리오 비교", [
        f"- {_md_text(x['title'])} · 일일 {x['daily_units']} 유닛 · 절약 {x['saved_units']} "
        f"· 수명 {str(x['life']) + '배' if x['life'] is not None else '—'} · 월 절약 {x['monthly_saved']}"
        for x in data.get("scenarios") or []
    ])
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 6. 라우트
# ---------------------------------------------------------------------------


@app.get("/api/report")
def api_report():
    formats = {"md": (build_report, "text/markdown"), "csv": (build_report_csv, "text/csv"),
               "json": (build_report_json, "application/json")}
    fmt = request.args.get("format", "md")
    if fmt not in formats:
        return jsonify(error="지원하지 않는 형식입니다."), 400
    builder, mime = formats[fmt]
    try:
        report = builder(api_load())
    except Exception:
        report = builder(empty_payload(error=True))
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M")
    return Response(report, content_type=f"{mime}; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="pickle-credit-report-{stamp}.{fmt}"',
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/api/load")
def api_load_route():
    try:
        return jsonify(api_load())
    except Exception:
        # 내부 오류 문구는 화면에 흘리지 않는다.
        return jsonify(empty_payload(error=True))


@app.get("/api/health")
def api_health():
    root = actions_dir()
    return jsonify({"ok": True, "dir_exists": os.path.isdir(root)})


@app.get("/")
def index():
    """로컬에서 미리 볼 때: http://127.0.0.1:7860/ (피클 안에서는 화면이 따로 열린다)"""
    return send_from_directory(APP_DIR, "index.html")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=7860)
