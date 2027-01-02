# ⚡ Pickle Routine Credit Saver

[![GitHub stars](https://img.shields.io/github/stars/lsszz2100/pickle-credit-optimizer?style=social)](https://github.com/lsszz2100/pickle-credit-optimizer/stargazers)

**English** · [한국어](README.ko.md) · [中文](README.zh.md) · [日本語](README.ja.md)

A mini-app that scans the recurring routines running in Pickle, finds the ones **that wake the AI every time even when nothing new arrived**, and prescribes how to skip them for free with a `check.sh` pre-condition.

It reads routine names, intervals and run history and shows **the 30-day free-defence count, a 24-hour pile-up diagnosis and a credit-burn simulator** on one screen. Other people's routine names, accounts and mail contents are not in this app.

> **Language note** — the app UI is in Korean; this README is the English introduction.

## 🥒 Install in three lines

1. **Copy** the sentence below exactly.
2. Paste it into the Pickle chat and **send it**.
3. Open the **"Pickle Routine Credit Saver"** card that appears.

```text
아래 두 주소의 index.html과 app.py를 받아서 '피클 루틴 크레딧 절약 진단기' 미니앱 만들어 줘. 두 파일은 고치지 말고 그대로 써 줘: https://raw.githubusercontent.com/lsszz2100/pickle-credit-optimizer/main/index.html , https://raw.githubusercontent.com/lsszz2100/pickle-credit-optimizer/main/app.py
```

Each time the app opens it re-reads the `scheduled-actions/` folder in your own workspace, so a routine you add later is picked up by simply reopening it.
(If the screen is opened without the app files it switches to **manual entry mode**, where routine names and intervals alone give the same calculation.)

> **New to Pickle?** Pickle is a personal AI assistant for iPhone and Android. Install it through [pickle.com/i/DTPK7SW3](https://pickle.com/i/DTPK7SW3) (invite code `DTPK7SW3`). When the invitation is completed, both sides receive one full usage reset ticket. Available in Korea, the United States, Japan, Hong Kong, Singapore and Türkiye. This is my own invite link, so I also receive a ticket when you finish signing up.

## What it shows

| Tab | Content |
|---|---|
| **My routines** | Ranks routines without a pre-check (`check.sh`) as savings candidates and produces the command to apply to the selected one. For heavy routines that open a browser every time, it also suggests switching to an API or a script. |
| **Defence & pile-up** | A bar chart of the last 7 days — **free defence (zero-cost skips) vs actual AI runs** — with the 30-day total and the measured defence rate. Shows the top three hours where fixed-time routines pile up, and the quiet hours. |
| **Routine Health Score** | See a score out of 100, a grade from S to D, and a tip for the weakest of five areas in live or manual mode. |
| **Simulator** | Computes daily units per routine as `runs per day × measured run rate × task weight`, and shows by how much credit lifetime grows when optimization is on. |
| **Scenario presets** | Compare daily usage and monthly savings for the current setup, recommended routines, high-cost routines or all available optimizations. |
| **CSV/JSON/Markdown reports** | Save a local scan as a Markdown summary, a CSV table of routines or JSON with scenarios. |
| **Presets & generator** | Four proven `check.sh` patterns (mail, notices, collection, queue) and a generator that turns your routine's name, type and interval into an optimization command. |

## How the numbers are computed

- **Runs per day** — all of these notations are read:

  | Notation | Reading |
  |---|---|
  | `repeat: daily` / `daily 09:00` / `매일 09:00` | once a day (the time goes into the timetable) |
  | `repeat: interval` + `every: 15m / 30m / 2h / 6h / 12h` / `every 30m` | 24h ÷ interval (15m=96, 30m=48, 2h=12, 6h=4, 12h=2) |
  | `repeat: weekly` + `weekday: [mon, wed]` / `weekly mon,wed 15:00` | number of days ÷ 7 |
  | `repeat: once` / `once 2026-12-31 10:00` | converted to 1/30 per month (one-off) |
  | a bare number such as `schedule: 30` | minutes |

- **Measured run rate** — counts the actual run times in the `runs/` folder and compares them with the theoretical count. For a routine with `check.sh`, the rate is "actual AI wake-ups divided by due occurrences", clamped to 0–100%.
- **Task weight** — 5x when the body has two or more browser actions (login, click, screenshot, upload and so on); 2.5x when API, CLI or HTTP calls appear or the body is long; otherwise 1x.
- **Free defence estimate** — per day, `theoretical runs − actual runs`. Days before registration are excluded and the value is clamped at zero (year-end and new-year boundaries included).
- **Expected saving of a candidate** — multiplied by a conservative rate per category (mail, collection, sync 75%; notices, page watching, cleanup 70%). Generation and publishing routines are excluded as "work that cannot be skipped".
- **Order of judgment** — the title and folder name are read first (high confidence); only when they do not reveal the nature is clear evidence in the body used as a secondary signal (reply, collection, sync, queue). Common words such as "check" or "mail" in the body do not cause misclassification.
- Simulator units are a **relative index**. They are not multiplied by a real credit price; they show the share between routines and the before/after ratio.
- Apply a comparison preset in the simulator, then check any routines you want to exclude.

## Safety — what it reads and what it does not

- **Reads**: the head of `action.md` (YAML: title, schedule) and the body length, `meta.json` (registration time, state), the `runs/` folder names, and **whether** `check.sh` exists.
- **Does not read**: the contents of `check.sh`, `state/`, the body of run logs, mail, accounts or tokens. It makes no outbound requests either — every calculation finishes inside the app on this device.
- **Does not stop on broken input**: a missing `scheduled-actions` folder, a broken `meta.json` or broken YAML at the head of `action.md` produces no 500 error; it computes what it can (broken YAML is recovered by reading the title and schedule lines directly).
- **Stays inside the folder**: symbolic links pointing outside `scheduled-actions` are not followed.
- **Paused routines excluded**: routines with `state: paused` or `disabled` are left out, and the screen shows how many were excluded.
- **On screen**: every value, including routine names, is HTML-escaped, and when put into a prompt string newlines and quotes are removed and the text is trimmed to 80 characters.
- Routines typed in on the screen are stored only on that device.

## Running it yourself (for development and checking)

```bash
pip install flask pyyaml
CREDIT_ACTIONS_DIR=/path/to/scheduled-actions CREDIT_TZ_OFFSET=9 python3 app.py
# open http://127.0.0.1:7860/ in a browser
```

If `CREDIT_ACTIONS_DIR` is empty the default `/workspace/scheduled-actions` is used. The time zone comes from `CREDIT_TZ_OFFSET` (default 9, Korea time).

## Files

```
index.html      screen (the mini-app page). Without a backend it runs in manual entry mode
app.py          backend (Flask). A single /api/load returns the diagnosis
README.md       this document
README.ko.md    Korean introduction
tests/test_app.py  unit tests (48 kinds of other-user environments)
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests cover seven schedule notations, broken YAML, missing metadata, missing folder, symbolic-link escape, `once` / `interval` / `weekly` arithmetic, year-end date boundaries, excluding paused routines, Korean and English keyword classification, and calculation invariants (never negative, rate between 0 and 1).
Health score tests cover grade boundaries, malformed input, Markdown and JSON reports, and Python–JavaScript parity when Node.js is available.

⭐ If this mini-app saves your routine credits, [star the repository](https://github.com/lsszz2100/pickle-credit-optimizer/stargazers) — issues and ideas are welcome.

## License

MIT. Change it freely and share it again. When you do, fitting it to your own Pickle is recommended (for example: "include publishing routines as candidates too").
