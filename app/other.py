"""기타 지표: 키워드 검색이 아닌 월별 통계(지금은 스팀 게임 공급).

- 스팀 월별 신작 수 · AI 사용 표시 게임 수 · 비중
  출처: 게임스차트 'Steam games with an AI disclosure, month by month'(스팀DB 집계를 표로 정리한 페이지)
- seed/other/steam.csv 로 첫 값을 채우고(2022·2023년은 자체 추정), 서버가 12시간마다 페이지를 받아 새 달·수정된 값을 덮어씀.
- 페이지 형식이 바뀌어 못 읽으면 기존 값은 그대로 두고 실패 사유만 meta 에 남김.
"""
import html
import re
import threading
import time

import requests

from . import config as C
from .db import q, x

# 키워드 → 그 키워드 화면의 '기타 지표' 탭에 보여 줄 통계
OTHER_BY_KW = {"steam": "steam"}


def for_keyword(name):
    return OTHER_BY_KW.get((name or "").strip().lower())


STEAM_URL = "https://gameschart.com/data/steam-ai-disclosure-count/"
SEED_FILE = C.ROOT / "seed" / "other" / "steam.csv"
EVERY = 12 * 3600
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
ROW = re.compile(r"(" + "|".join(MONTHS) + r")\s+(20\d{2})\s+([\d,]+)\s+([\d,]+)\s+([\d.]+)")


def init():
    x("""CREATE TABLE IF NOT EXISTS other_monthly(
          metric TEXT, month TEXT, value REAL, est INTEGER DEFAULT 0, updated_at TEXT,
          PRIMARY KEY(metric, month))""")
    _load_seed()


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _put(metric, month, value, est, replace=True):
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    x(f"{verb} INTO other_monthly VALUES(?,?,?,?,?)", (metric, month, value, est, _now()))


def _load_seed():
    """처음 한 번 채우기용 — 이미 있는 값(자동 갱신으로 받은 값)은 건드리지 않음."""
    if not SEED_FILE.exists():
        return
    for line in SEED_FILE.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or line.startswith("month"):
            continue
        p = line.split(",")
        if len(p) < 5:
            continue
        m, est = p[0].strip(), int(p[4] or 0)
        for metric, v in (("steam_releases", p[1]), ("steam_ai_count", p[2]), ("steam_ai_share", p[3])):
            if v.strip():
                _put(metric, m, float(v), est, replace=False)


def parse_steam(text):
    """페이지 HTML → [(YYYY-MM, 신작 수, AI 표시 수, 비중%)]. 표의 한 줄 = '월 연도 | 신작 | AI | 비중'."""
    t = html.unescape(re.sub(r"<[^>]+>", " ", text))
    t = re.sub(r"[|\s]+", " ", t)
    out = {}
    for mon, yr, rel, ai, share in ROW.findall(t):
        rel, ai, share = int(rel.replace(",", "")), int(ai.replace(",", "")), float(share)
        if rel <= 0 or ai > rel or abs(ai / rel * 100 - share) > 1.5:   # 표가 아닌 본문 숫자는 버림
            continue
        out[f"{yr}-{MONTHS.index(mon) + 1:02d}"] = (rel, ai, share)
    return [(m, *v) for m, v in sorted(out.items())]


def fetch_steam():
    r = requests.get(STEAM_URL, timeout=60, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/124.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9"})
    r.raise_for_status()
    rows = parse_steam(r.text)
    if len(rows) < 12:
        raise ValueError(f"표를 못 읽음({len(rows)}줄) — 페이지 형식이 바뀌었을 수 있음")
    for m, rel, ai, share in rows:
        _put("steam_releases", m, rel, 0)
        _put("steam_ai_count", m, ai, 0)
        _put("steam_ai_share", m, share, 0)
    return rows


def _meta(key, value):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, value, time.time()))


def refresh_steam():
    try:
        rows = fetch_steam()
        _meta("other:steam:ok", f"{_now()}|{rows[-1][0]}|{len(rows)}")
        _meta("other:steam:err", "")
        return {"ok": True, "rows": len(rows), "latest": rows[-1][0]}
    except Exception as e:
        _meta("other:steam:err", f"{_now()}|{type(e).__name__}: {e}"[:300])
        return {"ok": False, "error": str(e)[:200]}


def _loop():
    time.sleep(30)   # 서버가 다 뜬 뒤에
    while True:
        last = q("SELECT updated_at FROM meta WHERE key='other:steam:ok'")
        if not last or time.time() - last[0]["updated_at"] > EVERY - 60:
            refresh_steam()
        time.sleep(1800)


def start():
    threading.Thread(target=_loop, daemon=True, name="other-steam").start()


def steam_data():
    rows = q("SELECT metric, month, value, est FROM other_monthly WHERE metric LIKE 'steam_%' ORDER BY month")
    out = {"releases": {}, "ai_count": {}, "ai_share": {}, "est": {}}
    for r in rows:
        k = r["metric"][len("steam_"):]
        out[k][r["month"]] = r["value"]
        if r["est"]:
            out["est"][r["month"]] = 1
    ok = (q("SELECT value FROM meta WHERE key='other:steam:ok'") or [{"value": ""}])[0]["value"]
    err = (q("SELECT value FROM meta WHERE key='other:steam:err'") or [{"value": ""}])[0]["value"]
    out["months"] = sorted(out["releases"])
    out["updated"] = ok.split("|")[0] if ok else ""
    out["error"] = err
    out["source"] = STEAM_URL
    return out
