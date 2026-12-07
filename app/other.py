"""기타 지표: 키워드 검색이 아닌 월별 통계(스팀·로블록스 게임 공급).

[로블록스]
- 오프패스 '일주일에 새로 뜬 게임 수'(동접 25명 첫 돌파) 월평균: seed/other/roblox_offpath.csv
  (차트 이미지를 읽은 자체 추정. 원데이터 비공개라 자동 갱신 없음)
- 로워처 주간 리포트(신규 게임·알고리즘 브레이크아웃·평균 동접): seed/other/roblox_rowatcher.csv 로 첫 값,
  12시간마다 rowatcher.com/news/roblox-week-in-numbers-YYYY-wNN 을 찾아 새 주를 추가.

[스팀]

- 스팀 월별 신작 수 · AI 사용 표시 게임 수 · 비중
  출처: 게임스차트 'Steam games with an AI disclosure, month by month'(스팀DB 집계를 표로 정리한 페이지)
- seed/other/steam.csv 로 첫 값을 채우고(2022·2023년은 자체 추정), 서버가 12시간마다 페이지를 받아 새 달·수정된 값을 덮어씀.
- 페이지 형식이 바뀌어 못 읽으면 기존 값은 그대로 두고 실패 사유만 meta 에 남김.
"""
import datetime as dt
import html
import re
import threading
import time

import requests

from . import config as C
from .db import q, x

# 키워드 → 그 키워드 화면의 '기타 지표' 탭에 보여 줄 통계
OTHER_BY_KW = {"steam": "steam", "roblox": "roblox"}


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
    _load_roblox_seed()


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


def _due(name):
    """마지막 '시도' 뒤 12시간이 지났으면 True (실패해도 30분마다 두드리지 않게)."""
    last = q("SELECT updated_at FROM meta WHERE key=?", (f"other:{name}:try",))
    return not last or time.time() - last[0]["updated_at"] > EVERY - 60


def _loop():
    time.sleep(30)   # 서버가 다 뜬 뒤에
    while True:
        for name, fn in (("steam", refresh_steam), ("roblox", refresh_roblox)):
            if _due(name):
                _meta(f"other:{name}:try", _now())
                fn()
        time.sleep(1800)


def start():
    threading.Thread(target=_loop, daemon=True, name="other-stats").start()


REFRESH = {}   # 이름 → 갱신 함수 (아래에서 채움)
DATA = {}      # 이름 → 화면용 자료 함수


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


# ───────────── 로블록스 ─────────────
RBX_OFFPATH_SEED = C.ROOT / "seed" / "other" / "roblox_offpath.csv"
RBX_RW_SEED = C.ROOT / "seed" / "other" / "roblox_rowatcher.csv"
RW_URL = "https://rowatcher.com/news/roblox-week-in-numbers-{y}-w{w}"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}


def _seed_rows(path):
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or line[0].isalpha():
            continue
        rows.append([c.strip() for c in line.split(",")])
    return rows


def _load_roblox_seed():
    # 오프패스는 자동 갱신이 없으니 seed 파일이 정본 → 항상 덮어씀(파일을 고쳐 올리면 바로 반영)
    for p in _seed_rows(RBX_OFFPATH_SEED):
        if len(p) >= 2 and p[1]:
            _put("rbx_offpath", p[0], float(p[1]), int(p[2] or 0) if len(p) > 2 else 0)
    # 로워처는 자동으로 받은 값이 우선 → 없는 주만 채움
    for p in _seed_rows(RBX_RW_SEED):
        if len(p) < 4:
            continue
        for metric, v in (("rbx_rw_new", p[1]), ("rbx_rw_brk", p[2]), ("rbx_rw_ccu", p[3])):
            if v:
                _put(metric, p[0], float(v), 0, replace=False)


_NUM = r"(\d{1,3}(?:,\d{3})+|\d+)"
_RE_NEW = re.compile(_NUM + r"\s+new\s+games", re.I)
_RE_BRK = [re.compile(_NUM + r"\s+(?:titles\s+|games\s+)?(?:achieved\s+|saw\s+)?algorithm(?:ic)?\s+breakouts?", re.I),
           re.compile(_NUM + r"\s+(?:games\s+|titles\s+)?(?:were\s+)?flagged\s+by\s+the\s+algorithm", re.I),
           re.compile(r"algorithm\s+flagged\s+" + _NUM, re.I),
           re.compile(_NUM + r"\s+algorithm-flagged", re.I),
           re.compile(r"algorithm(?:ic)?\s+breakouts?\s*[:：]?\s*" + _NUM, re.I)]
_RE_CCU = [re.compile(r"avg(?:\.|erage)?\s+CCU\s+(?:of\s+|was\s+|at\s+)?([\d.]+)\s*M\b", re.I),
           re.compile(r"averag(?:ing|ed)\s+(?:about\s+)?([\d.]+)\s*M\b", re.I),
           re.compile(r"average\s+CCU\s*[:：]?\s*([\d.]+)\s*M\b", re.I)]


def parse_rowatcher(text):
    """주간 리포트 HTML → (신규 게임, 브레이크아웃, 평균 동접 M). 못 읽은 칸은 None."""
    t = html.unescape(re.sub(r"<[^>]+>", " ", text))
    t = re.sub(r"\s+", " ", t)
    n = lambda s: int(s.replace(",", ""))
    m = _RE_NEW.search(t)
    new = n(m.group(1)) if m else None
    brk = None
    for r in _RE_BRK:
        m = r.search(t)
        if m:
            brk = n(m.group(1))
            break
    ccu = None
    for r in _RE_CCU:
        m = r.search(t)
        if m and 1 <= float(m.group(1)) <= 200:
            ccu = float(m.group(1))
            break
    if new is not None and new < 1000:   # 본문 다른 숫자를 잘못 잡은 것
        new = None
    return new, brk, ccu


def _week_slugs(monday):
    y, w, _ = monday.isocalendar()
    return [RW_URL.format(y=y, w=f"{w:02d}")] + ([RW_URL.format(y=y, w=w)] if w < 10 else [])


def fetch_rowatcher_week(monday):
    for url in _week_slugs(monday):
        r = requests.get(url, timeout=40, headers=UA)
        if r.status_code == 404:
            continue
        r.raise_for_status()
        new, brk, ccu = parse_rowatcher(r.text)
        if new is None and brk is None:
            raise ValueError(f"{url} 숫자를 못 읽음 — 페이지 형식이 바뀌었을 수 있음")
        return new, brk, ccu
    return None   # 아직 안 올라옴(또는 그 주는 리포트 없음)


def refresh_roblox():
    """마지막으로 가진 주 다음 주부터, 끝난 주까지 리포트를 찾아 추가."""
    try:
        have = q("SELECT MAX(month) AS m FROM other_monthly WHERE metric='rbx_rw_new'")
        last = dt.date.fromisoformat(have[0]["m"]) if have and have[0]["m"] else dt.date(2026, 7, 20)
        today = dt.date.today()
        added, wk = [], last + dt.timedelta(days=7)
        while wk + dt.timedelta(days=7) <= today:   # 일요일까지 끝난 주만
            got = fetch_rowatcher_week(wk)
            if got:
                new, brk, ccu = got
                for metric, v in (("rbx_rw_new", new), ("rbx_rw_brk", brk), ("rbx_rw_ccu", ccu)):
                    if v is not None:
                        _put(metric, wk.isoformat(), float(v), 0)
                added.append(wk.isoformat())
            wk += dt.timedelta(days=7)
            time.sleep(2)
        latest = q("SELECT MAX(month) AS m FROM other_monthly WHERE metric='rbx_rw_new'")[0]["m"]
        _meta("other:roblox:ok", f"{_now()}|{latest}|{len(added)}")
        _meta("other:roblox:err", "")
        return {"ok": True, "added": added, "latest": latest}
    except Exception as e:
        _meta("other:roblox:err", f"{_now()}|{type(e).__name__}: {e}"[:300])
        return {"ok": False, "error": str(e)[:200]}


def roblox_data():
    rows = q("SELECT metric, month, value, est FROM other_monthly WHERE metric LIKE 'rbx_%' ORDER BY month")
    out = {"offpath": {}, "offpath_partial": {}, "rw_new": {}, "rw_brk": {}, "rw_ccu": {}}
    for r in rows:
        k = r["metric"][len("rbx_"):]
        out[k][r["month"]] = r["value"]
        if k == "offpath" and r["est"]:
            out["offpath_partial"][r["month"]] = 1
    ok = (q("SELECT value FROM meta WHERE key='other:roblox:ok'") or [{"value": ""}])[0]["value"]
    err = (q("SELECT value FROM meta WHERE key='other:roblox:err'") or [{"value": ""}])[0]["value"]
    out["months"] = sorted(out["offpath"])
    out["weeks"] = sorted(set(out["rw_new"]) | set(out["rw_brk"]))
    out["updated"] = ok.split("|")[0] if ok else ""
    out["error"] = err
    out["source"] = "https://rowatcher.com/news"
    return out


REFRESH.update({"steam": refresh_steam, "roblox": refresh_roblox})
DATA.update({"steam": steam_data, "roblox": roblox_data})
