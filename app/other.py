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
import json
import os
import re
import threading
import time

import requests

from . import config as C
from .db import q, x
from . import amazon, echotik, rx, ttshop

# 키워드 → 그 키워드 화면의 '기타 지표' 탭에 보여 줄 통계
# 여러 지표를 한 탭에 보이려면 '+' 로 이음
OTHER_BY_KW = {"steam": "steam", "roblox": "roblox+web_roblox", "blokees": "walmart_blokees+ship_blokees", "bandai": "ship_bandai", "binggrae": "ship_binggrae", "buldak": "walmart_samyang+ship_samyang",
               "medicube": "ttshop_medicube+walmart_medicube+ship_apr", "nissin": "walmart_nissin", "anker": "walmart_anker",
               "kbeauty": "ship_silicon2", "muse ai": "web_muse",
               "on running": "web_on", "mercari": "web_mercari", "oura ring": "web_oura", "hims": "web_hims",
               "nike": "web_nike", "ulta": "web_ulta", "uniqlo": "web_uniqlo",
               "zoryve": "rx_skin",
               "sharkninja": "echotik_sharkninja", "popmart": "echotik_popmart"}


def for_keyword(name):
    v = OTHER_BY_KW.get((name or "").strip().lower())
    if v and v.startswith("echotik_") and not echotik.data(v[8:])["updated"]:   # 아직 받은 주가 없으면 빈 탭을 만들지 않음
        return None
    return v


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
    wm_init()
    ship_init()
    amazon.init()
    rx.init()
    echotik.init()
    ttshop.init()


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
    """마지막 '시도' 뒤 12시간이 지났으면 True (실패해도 30분마다 두드리지 않게).
    월마트는 주 1번: 한국 시간 일요일 밤 9시 이후, 지난 시도에서 6일 넘게 지났을 때만."""
    last = q("SELECT updated_at FROM meta WHERE key=?", (f"other:{name}:try",))
    if name.startswith("walmart_"):
        kst = dt.datetime.utcnow() + dt.timedelta(hours=9)
        if kst.weekday() != 6 or kst.hour < 21:
            return False
        return not last or time.time() - last[0]["updated_at"] > 6 * 86400
    if name.startswith("ttshop_"):   # 돈이 드는 호출 → 지난 기록에서 이레가 지났을 때만
        return ttshop.due(name[7:])
    if name.startswith("echotik_"):   # 무료 호출 100번 → 새 주가 찼을 때만
        return echotik.due(name[8:])
    if name == "rx_skin":   # 분기에 한 번 바뀌는 자료 → 주 1번이면 충분
        return not last or time.time() - last[0]["updated_at"] > 7 * 86400
    return not last or time.time() - last[0]["updated_at"] > EVERY - 60


def _loop():
    time.sleep(30)   # 서버가 다 뜬 뒤에
    for b in echotik.SHOPS:   # 점검용: 받아 둔 주간 판매량을 로그에
        print("echotik 주간", b, json.dumps(echotik.weeks(b)), flush=True)
    while True:
        for name, fn in (("steam", refresh_steam), ("roblox", refresh_roblox), ("walmart_blokees", refresh_walmart),
                         ("walmart_samyang", refresh_samyang), ("walmart_medicube", refresh_medicube),
                         ("walmart_nissin", refresh_nissin), ("walmart_anker", refresh_anker),
                         ("web", refresh_web), ("rx_skin", rx.refresh),
                         *((f"ttshop_{b}", lambda b=b: ttshop.refresh(b)) for b in ttshop.SHOPS),
                         *((f"echotik_{b}", lambda b=b: echotik.refresh(b)) for b in echotik.SHOPS)):
            if _due(name):
                _meta(f"other:{name}:try", _now())
                fn()
        time.sleep(1800)


def start():
    threading.Thread(target=_loop, daemon=True, name="other-stats").start()
    # amazon.start()  # 12/16 사용자 결정: 유료 없이 멈춤(무료 Apify로는 판매 순위 이력 없음) — 자동 수집 안 함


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





# ───────────── 월마트 블로키 (키워드 blokees 의 기타 지표) ─────────────
"""미국 월마트 '블로키' 브랜드 페이지.
- 글 리뷰 작성일(seed/other/walmart_blokees/reviews.csv): 제품별 하루 글 리뷰 수 → 월·주별 IP 합계. 별점만 남긴 평가는 날짜가 없어 빠짐.
- 베스트셀러순 목록(seed/other/walmart_blokees/daily_listing.csv): 날마다 순위·별점 수.
- 월마트는 서버 직접 접속을 막음. 레일웨이 변수 KT_APISH_KEY(API.SH, 월 1,000회 무료)가 있으면 서버가 12시간마다 받고,
  없으면 Claude 예약 작업이 매일 같은 자료를 seed CSV 로 올려 재배포 때 채움.
"""
WM_DIR = C.ROOT / "seed" / "other" / "walmart_blokees"
WM_MIN_RATINGS = 50   # 이 이상 별점 받은 상품은 글 리뷰도 따라감
WM_IP = [("마블", ("marvel", "infinity saga", "deadpool", "wolverine", "spider-man", "venom", "daredevil")),
         ("스타워즈", ("star wars", "mandalorian", "darth", "skywalker")),
         ("쥬라기 월드", ("jurassic",)),
         ("DC", (" dc ", "dc champion", "dc defender", "dc comics", "batman", "superman", "nightwing", "justice league")),
         ("나루토", ("naruto",)), ("하츠네 미쿠", ("miku",)), ("에반게리온", ("evangelion",)),
         ("세인트 세이야", ("saint seiya",)), ("록맨", ("mega man",)), ("울트라맨", ("ultraman",)),
         ("트랜스포머", ("transformers", "transformer", "optimus", "megatron", "bumblebee", "scourge", "mirage", "g1 ",
                         "galaxy version", "galaxy series", "shining version", "shiny version", "defender version",
                         "wheels", "classic figure", "classic class", "action edition", "volcanicus", "devastator",
                         "bruticus", "advent calendar", "starscream", "soundwave", "shockwave", "unicron", "sixshot"))]


def wm_ip(title):
    t = " " + (title or "").lower() + " "
    for ip, keys in WM_IP:
        if any(k in t for k in keys):
            return ip
    return "기타"


def wm_init():
    for t in ("wm", "sy", "mc", "ns", "ak"):   # 블로키·삼양식품(불닭)·메디큐브·닛신·앤커
        x(f"""CREATE TABLE IF NOT EXISTS {t}_rev(id TEXT, day TEXT, n INTEGER, ninc INTEGER, nunk INTEGER,
              PRIMARY KEY(id, day))""")
        x(f"CREATE TABLE IF NOT EXISTS {t}_prod(id TEXT PRIMARY KEY, title TEXT)")
        x(f"""CREATE TABLE IF NOT EXISTS {t}_list(day TEXT, rank INTEGER, id TEXT, title TEXT, ratings INTEGER,
              PRIMARY KEY(day, rank))""")
    _wm_load_seed()


def _wm_put_rev(pid, day, n, ninc, nunk, tbl="wm"):
    # 같은 날을 여러 번 받으면 큰 값을 남김(나중에 받은 쪽이 그날 리뷰를 더 많이 봤음)
    x(f"""INSERT INTO {tbl}_rev VALUES(?,?,?,?,?) ON CONFLICT(id, day) DO UPDATE SET
          n=MAX(n, excluded.n), ninc=MAX(ninc, excluded.ninc), nunk=MIN(nunk, excluded.nunk)""",
      (pid, day, n, ninc, nunk))


def _wm_load_seed():
    import csv
    f = WM_DIR / "reviews.csv"
    if f.exists():
        agg = {}
        with f.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                k = (r["walmart_id"], r["date"])
                a = agg.setdefault(k, [0, 0, 0])
                a[0] += 1
                a[1] += r["incentivized"] == "1"
                a[2] += r["incentivized"] == ""
                x("INSERT OR IGNORE INTO wm_prod VALUES(?,?)", (r["walmart_id"], r["product"]))
        for (pid, day), (n, ni, nu) in agg.items():
            _wm_put_rev(pid, day, n, ni, nu)
    f = WM_DIR / "daily_listing.csv"
    if f.exists():
        with f.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                x("INSERT OR IGNORE INTO wm_list VALUES(?,?,?,?,?)",
                  (r["date"], int(r["rank"]), r["walmart_id"], r["title"],
                   int(r["ratings"]) if r["ratings"] else None))


def _walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _mdy(s):
    s = str(s)
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else None


def wm_apply_reviews(pid, rows, full_page=50, tbl="wm"):
    """최신 리뷰 한 쪽을 반영. 쪽이 꽉 찼으면 가장 오래된 날은 잘렸을 수 있어 뺌."""
    if not rows:
        return 0
    days = sorted({d for d, _ in rows})
    if len(rows) >= full_page:
        days = days[1:]
    for day in days:
        r = [inc for d, inc in rows if d == day]
        _wm_put_rev(pid, day, len(r), sum(r), 0, tbl)
    return len(days)


APISH = "https://api.api.sh/walmart/v1"


APISH_MONTH_CAP = 900   # 무료 월 1,000회 — 넘기 전에 멈춤 (12월은 시험으로 약 60회 이미 씀)
WM_REVIEW_PAGES = 6     # 상품당 리뷰 최대 6쪽(60개) — 주 1번이라 지난 2주 치를 다 덮을 만큼 넘김


def _apish(path, **params):
    key = f"other:walmart_blokees:credits:{dt.datetime.utcnow():%Y-%m}"   # 블로키·불닭 같이 씀
    used = int(((q("SELECT value FROM meta WHERE key=?", (key,)) or [{"value": "0"}])[0]["value"]) or 0)
    if used >= APISH_MONTH_CAP:
        raise RuntimeError(f"이번 달 API.SH 사용 {used}회 — 무료 한도 보호로 멈춤")
    _meta(key, str(used + 1))
    r = requests.get(f"{APISH}/{path}", params=params, timeout=60,
                     headers={"x-api-key": os.environ.get("KT_APISH_KEY", "")})
    r.raise_for_status()
    return r.json()


def _apish_items(js):
    """검색 응답 → [(상품번호, 이름, 별점 수, 판매자)] 순서대로. 광고 상품은 뺌."""
    out, seen = [], set()
    for d in _walk(js):
        i = d.get("id") or d.get("us_item_id") or d.get("item_id")
        if i and d.get("name") and "review_count" in d and not d.get("sponsored") and str(i) not in seen:
            seen.add(str(i))
            n = d.get("review_count")
            out.append((str(i), d["name"], int(n) if isinstance(n, (int, float)) else None, d.get("seller") or ""))
    return out


_DATE_KEYS = ("submission_time", "submitted_at", "submission_date", "review_date", "date", "created_at", "published_at")


def _apish_reviews(js):
    """리뷰 응답 → [(날짜, 인센티브 여부)]. 날짜는 리뷰의 date 칸(M/D/YYYY)."""
    out = []
    for d in _walk(js):
        if not isinstance(d, dict) or not any(k in d for k in ("rating", "text", "title", "review_text")):
            continue
        day = None
        for k in _DATE_KEYS:
            if d.get(k):
                day = _mdy(d[k])
                if day:
                    break
        if day:
            out.append((day, "incentiv" in json.dumps(d, ensure_ascii=False).lower()))
    return out


# ───────────── 삼양식품 불닭 (키워드 buldak 의 기타 지표) ─────────────
SY_LINES = [("탱글", ("tangle",)), ("맥앤치즈", ("mac & cheese", "mac and cheese", "mac n cheese")),
            ("소스", ("sauce",)), ("떡볶이", ("tteokbokki", "topokki", "rice cake")),
            ("컵·큰사발", ("big bowl", " bowl", " cup")), ("봉지라면", ("pack", "ramen", "noodle"))]


def sy_line(title):
    t = " " + (title or "").lower() + " "
    for k, keys in SY_LINES:
        if any(w in t for w in keys):
            return k
    return "기타"


# ───────────── 메디큐브 (키워드 medicube 의 기타 지표) ─────────────
MC_LINES = [("PDRN 핑크", ("pdrn",)), ("제로 모공", ("zero",)), ("콜라겐", ("collagen",)),
            ("코직산·강황", ("kojic", "turmeric")), ("비타민C", ("vita c", "vitamin c")), ("TXA", ("txa",))]


def mc_line(title):
    t = (title or "").lower()
    for k, keys in MC_LINES:
        if any(w in t for w in keys):
            return k
    return "기타"


# ───────────── 닛신·앤커 (2027-01-01부터 받음) ─────────────
NS_LINES = [("컵누들", ("cup noodles", "cup noodle")), ("탑라멘", ("top ramen",)), ("차우멘", ("chow mein",)),
            ("핫앤스파이시", ("hot & spicy", "hot and spicy")), ("라오", ("raoh",))]
AK_LINES = [("보조배터리", ("power bank", "battery pack", "powercore", "magnetic battery")), ("충전기", ("charger", "charging station")),
            ("케이블", ("cable",)), ("오디오", ("soundcore", "earbuds", "headphones", "speaker"))]


def _line_of(lines):
    def f(title):
        t = (title or "").lower()
        for k, keys in lines:
            if any(w in t for w in keys):
                return k
        return "기타"
    return f


ns_line, ak_line = _line_of(NS_LINES), _line_of(AK_LINES)


# 브랜드별 설정 — 같은 코드로 받음
WM_BRANDS = {
    "walmart_blokees": {
        "tbl": "wm", "q": "blokees", "pages": 5, "min_items": 40, "group": wm_ip,
        "keep": lambda name, seller: "blokee" in name.lower(),
        "track": lambda n: (n or 0) >= WM_MIN_RATINGS,   # 별점 50개 넘는 상품
        "source": "https://www.walmart.com/browse/blokees/YnJhbmQ6Qmxva2Vlcwieie"},
    "walmart_samyang": {
        "tbl": "sy", "q": "samyang", "pages": 3, "min_items": 10, "group": sy_line,
        # 월마트 직판만(외부 판매자의 묶음 상품은 중복이라 뺌)
        "keep": lambda name, seller: seller == "Walmart.com" and "samyang" in name.lower(),
        "track": lambda n: (n or 0) >= 1,                # 직판 상품 전부(신제품 포함)
        "source": "https://www.walmart.com/search?q=samyang"},
    "walmart_medicube": {
        "tbl": "mc", "q": "medicube", "pages": 3, "min_items": 10, "group": mc_line,
        "keep": lambda name, seller: seller == "Walmart.com" and "medicube" in name.lower(),
        "track": lambda n: (n or 0) >= 1,
        "source": "https://www.walmart.com/search?q=medicube"},
    "walmart_nissin": {
        "tbl": "ns", "q": "nissin", "pages": 3, "min_items": 10, "group": ns_line, "start_after": "2027-01-01",
        "keep": lambda name, seller: seller == "Walmart.com" and any(w in name.lower() for w in ("nissin", "cup noodles", "top ramen")),
        "track": lambda n: (n or 0) >= 1,
        "source": "https://www.walmart.com/search?q=nissin"},
    "walmart_anker": {   # 상품이 1,000개 넘어 베스트셀러순 첫 쪽(약 40개)만 — 월마트 직판·앤커 직영몰
        "tbl": "ak", "q": "anker", "pages": 1, "min_items": 10, "group": ak_line, "start_after": "2027-01-01",
        "keep": lambda name, seller: seller in ("Walmart.com", "AnkerDirect") and "anker" in name.lower(),
        "track": lambda n: (n or 0) >= 1,
        "source": "https://www.walmart.com/search?q=anker"},
}
WM_DEEP_PAGES = 120   # 처음 보는 상품은 리뷰 전체 기간을 거슬러 받음(10개씩, 최대 1,200개)


def refresh_wm_brand(key):
    """월마트는 서버 직접 접속을 봇으로 막음 → 월마트 자료 대행 API(API.SH, 월 1,000회 무료)로 받음.
    주 1번(일요일 밤): 베스트셀러순 목록 + 추적 상품 리뷰(지난 2주 치, 처음 보는 상품은 전체 기간)."""
    cfg, tbl = WM_BRANDS[key], WM_BRANDS[key]["tbl"]
    if cfg.get("start_after") and dt.datetime.utcnow().date().isoformat() < cfg["start_after"]:
        return {"ok": False, "error": f"{cfg['start_after']}부터 받기 시작(무료 횟수 아끼려고)"}
    if not os.environ.get("KT_APISH_KEY"):
        _meta(f"other:{key}:err", "")
        return {"ok": False, "error": "KT_APISH_KEY 없음"}
    try:
        today = dt.datetime.utcnow().date().isoformat()
        items, seen = [], set()
        for p in range(1, cfg["pages"] + 1):
            js = _apish("search", q=cfg["q"], sort="best_seller", page=p)
            raw = _apish_items(js)
            time.sleep(1)
            for g in raw:
                if cfg["keep"](g[1], g[3]) and g[0] not in seen:
                    seen.add(g[0])
                    items.append(g)
            if not raw or (isinstance(js, dict) and "next_page" in js and not js.get("next_page")):
                break   # 다음 쪽이 없으면 더 부르지 않음(1회 아낌)
        if len(items) < cfg["min_items"]:
            raise ValueError(f"상품 목록을 못 읽음({len(items)}개)")
        # 지난번 별점 수(오늘 전 가장 최근 기록) — 그대로면 새 리뷰가 없으니 리뷰를 안 부름
        before = {}
        for r in q(f"""SELECT l.id, l.ratings FROM {tbl}_list l JOIN (SELECT id, MAX(day) d FROM {tbl}_list
                       WHERE day<? GROUP BY id) m ON l.id=m.id AND l.day=m.d""", (today,)):
            before[r["id"]] = r["ratings"]
        x(f"DELETE FROM {tbl}_list WHERE day=?", (today,))
        for k, (i, name, n, _) in enumerate(items, 1):
            x(f"INSERT OR REPLACE INTO {tbl}_list VALUES(?,?,?,?,?)", (today, k, i, name, n))
        known = {r["id"] for r in q(f"SELECT DISTINCT id FROM {tbl}_rev")}
        track = [i for i, _, n, _ in items if cfg["track"](n)
                 and not (i in known and n is not None and before.get(i) == n)]   # 별점 수 그대로면 건너뜀
        skipped = sum(1 for i, _, n, _ in items if cfg["track"](n)) - len(track)
        names = {i: name for i, name, _, _ in items}
        # 월마트는 리뷰를 며칠 늦게 올림 → 지난 2주 치까지 다시 훑어 늦게 붙은 리뷰도 채움
        cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=14)).isoformat()
        done, nodate, calls, deep = 0, 0, 0, 0
        for pid in track:
            first = pid not in known
            deep += first
            rows, full = [], False
            for pg in range(1, (WM_DEEP_PAGES if first else WM_REVIEW_PAGES) + 1):
                got = _apish_reviews(_apish("reviews", url=pid, sort="submission-desc", page=pg))
                calls += 1
                time.sleep(1)
                rows += got
                full = len(got) >= 10
                if not full or (not first and min(r[0] for r in got) < cutoff):
                    break
            if not rows:
                nodate += 1
                continue
            x(f"INSERT OR IGNORE INTO {tbl}_prod VALUES(?,?)", (pid, names.get(pid, pid)))
            # 마지막 쪽이 꽉 찼으면 가장 오래된 날은 잘렸을 수 있어 뺌
            wm_apply_reviews(pid, rows, full_page=len(rows) if full else len(rows) + 1, tbl=tbl)
            done += 1
        _meta(f"other:{key}:ok", f"{_now()}|{today}|{len(items)}|리뷰 {done}개 상품({calls}회, 처음 받은 상품 {deep}), 별점 그대로라 건너뜀 {skipped}, 날짜 못 읽음 {nodate}")
        _meta(f"other:{key}:err", "")
        return {"ok": True, "items": len(items), "reviews_ok": done, "calls": calls, "reviews_nodate": nodate}
    except Exception as e:
        _meta(f"other:{key}:err", f"{_now()}|{type(e).__name__}: {e}"[:300])
        return {"ok": False, "error": str(e)[:200]}


def wm_brand_data(key):
    cfg = WM_BRANDS[key]
    tbl, grp = cfg["tbl"], cfg["group"]
    prod = {r["id"]: {"title": r["title"], "ip": grp(r["title"])} for r in q(f"SELECT id, title FROM {tbl}_prod")}
    rev = [[r["id"], r["day"], r["n"], r["ninc"]] for r in q(f"SELECT id, day, n, ninc FROM {tbl}_rev ORDER BY day")]
    days = [r["day"] for r in q(f"SELECT DISTINCT day FROM {tbl}_list ORDER BY day")]
    daily = {}   # 날 → 묶음(IP·제품군) → [별점 합계, 상위 40 안 상품 수, 상품 수]
    for r in q(f"SELECT day, rank, title, ratings FROM {tbl}_list"):
        a = daily.setdefault(r["day"], {}).setdefault(grp(r["title"]), [0, 0, 0])
        a[0] += r["ratings"] or 0
        a[1] += r["rank"] <= 40
        a[2] += 1
    last = days[-1] if days else None
    top = [[r["rank"], r["id"], r["title"], grp(r["title"]), r["ratings"]]
           for r in q(f"SELECT rank, id, title, ratings FROM {tbl}_list WHERE day=? ORDER BY rank", (last,))] if last else []
    prev = {}
    if len(days) > 1:
        prev = {r["id"]: r["ratings"] for r in q(f"SELECT id, ratings FROM {tbl}_list WHERE day=?", (days[-2],))}
    ok = (q("SELECT value FROM meta WHERE key=?", (f"other:{key}:ok",)) or [{"value": ""}])[0]["value"]
    err = (q("SELECT value FROM meta WHERE key=?", (f"other:{key}:err",)) or [{"value": ""}])[0]["value"]
    return {"products": prod, "rev": rev, "days": days, "daily": daily, "top": top, "prev": prev,
            "updated": ok.split("|")[0] if ok else (last or ""), "error": err, "status": ok, "source": cfg["source"]}


def refresh_walmart():
    return refresh_wm_brand("walmart_blokees")


def walmart_data():
    return wm_brand_data("walmart_blokees")


def refresh_samyang():
    return refresh_wm_brand("walmart_samyang")


def samyang_data():
    return wm_brand_data("walmart_samyang")


def refresh_medicube():
    return refresh_wm_brand("walmart_medicube")


def medicube_data():
    return wm_brand_data("walmart_medicube")


def refresh_nissin():
    return refresh_wm_brand("walmart_nissin")


def nissin_data():
    return {**wm_brand_data("walmart_nissin"), "start_after": WM_BRANDS["walmart_nissin"]["start_after"]}


def refresh_anker():
    return refresh_wm_brand("walmart_anker")


def anker_data():
    return {**wm_brand_data("walmart_anker"), "start_after": WM_BRANDS["walmart_anker"]["start_after"]}


REFRESH.update({"steam": refresh_steam, "roblox": refresh_roblox, "walmart_blokees": refresh_walmart,
                "walmart_samyang": refresh_samyang, "walmart_medicube": refresh_medicube,
                "walmart_nissin": refresh_nissin, "walmart_anker": refresh_anker})
DATA.update({"steam": steam_data, "roblox": roblox_data, "walmart_blokees": walmart_data, "walmart_samyang": samyang_data,
             "walmart_medicube": medicube_data, "walmart_nissin": nissin_data, "walmart_anker": anker_data})


# ───────────── 미국 해상 수입(임포트예티, 사람이 조회한 값) ─────────────
SHIP_DIR = C.ROOT / "seed" / "other" / "importyeti"
SHIP = {   # 파일, 제목 앞머리(누가 보낸/받은 — 받은 회사 기준과 보낸 회사 기준을 가려 씀), 설명, 출처
    "ship_samyang": ("samyang", "삼양식품 미국 법인이 받은", "삼양식품 미국 법인(삼양 아메리카)이 받은 화물이에요. 최근 12개월 삼양식품이 미국으로 보낸 것의 약 95%예요.",
                     "https://www.importyeti.com/company/samyang-america"),
    "ship_apr": ("apr", "에이피알 미국 법인이 받은", "에이피알 미국 법인(APR US)이 받은 화물이에요. 2026년은 거의 전부 메디큐브와 에이프릴스킨이에요. 월마트·코스트코가 직접 들여온 건 빠져 있어서 실제보다 적어요.",
                 "https://www.importyeti.com/company/apr-us"),
    "ship_silicon2": ("silicon2", "실리콘투가 미국으로 보낸", "실리콘투가 미국으로 보낸 화물 전체예요. 최근 12개월은 약 96%가 자회사 스타일코리안으로 갔어요.",
                      "https://www.importyeti.com/supplier/silicon2"),
    "ship_bandai": ("bandai", "반다이 미국 물류 법인이 받은", "반다이남코의 미국 물류 법인(반다이 로지팔 아메리카)이 받은 화물이에요. 건담 프라모델·피규어 같은 장난감이에요.",
                    "https://www.importyeti.com/company/bandai-logipal-america"),
    "ship_blokees": ("blokees", "블로키가 미국으로 보낸", "블로키 싱가포르·홍콩 법인이 보낸 화물에, 쿤산의 위탁 공장이 월마트로 바로 보낸 화물을 더했어요.",
                     "https://www.importyeti.com/supplier/bloks-singapore"),
    "ship_binggrae": ("binggrae", "빙그레가 미국으로 보낸", "빙그레가 미국으로 보낸 화물 전체예요. 지금까지 약 2/3가 메로나 같은 아이스크림, 약 1/4이 바나나맛우유 같은 가공우유예요. 아이스크림은 3~5월에 몰아 보내고, 겨울에는 우유 비중이 높아요.",
                      "https://www.importyeti.com/supplier/binggrae"),
}
# 받는 곳에 따라 두 갈래로 쌓아 그리는 것: 본 csv 이름, 둘째 csv, 둘째 이름, 자료 날짜(마지막 달이 덜 찼는지 가림), 덧붙이는 설명
SHIP_TWO = {
    "ship_blokees": {"base": "미국 법인·유통사", "key2": "blokees_wm", "name2": "월마트 직납", "asof": "2026-12-18", "notes": [
        "월마트 직납은 받는 곳이 월마트 본사로 적힌 화물이에요. 보낸 곳 이름이 두 가지(쿤산 하이후이, 운송 대행사 익스피다이터스)지만 같은 공장이고, 품목은 블로키 장난감으로 적혀 있어요.",
        "화물 한 건씩은 유료라 못 봤어요. 같은 짐이 두 번 적혔을 가능성은 낮지만 남아 있어요.",
        "월마트로 바로 간 기록은 25년 7월에 처음 나와요. 그 전에는 월마트에 들어간 물건도 미국 유통사 쪽에 섞여 있었던 것으로 보여요."]},
}


def _ship_checked():
    f = SHIP_DIR / "checked.txt"   # 매달 갱신 작업이 확인한 날짜를 적음
    return f.read_text().strip() if f.exists() else ""


def ship_init():
    x("""CREATE TABLE IF NOT EXISTS ship_m(key TEXT, month TEXT, shipments INTEGER, teu INTEGER, tons INTEGER,
          PRIMARY KEY(key, month))""")
    import csv
    for key in [v[0] for v in SHIP.values()] + [v["key2"] for v in SHIP_TWO.values()]:
        f = SHIP_DIR / f"{key}.csv"
        if f.exists():
            with f.open(encoding="utf-8") as fh:
                for r in csv.DictReader(fh):   # seed 가 정본 — 다시 확인할 때마다 파일을 고쳐 덮어씀
                    x("INSERT OR REPLACE INTO ship_m VALUES(?,?,?,?,?)",
                      (key, r["month"], int(r["shipments"]), int(r["teu"]), float(r["tons"])))   # 톤은 소수(킬로그램까지)일 수 있음


def _ship_rows(key):
    return {r["month"]: [r["shipments"], r["teu"], r["tons"]]
            for r in q("SELECT month, shipments, teu, tons FROM ship_m WHERE key=? ORDER BY month", (key,))}


def _ship_data(oid):
    key, flow, who, src = SHIP[oid]
    d = {"title": flow + " 해상 화물", "flow": flow, "who": who, "source": src, "m": _ship_rows(key), "checked": _ship_checked()}
    two = SHIP_TWO.get(oid)
    if two:
        d.update({"m2": _ship_rows(two["key2"]), "names": [two["base"], two["name2"]], "checked": two["asof"], "notes": two["notes"]})
    return d


for _oid in SHIP:
    DATA[_oid] = (lambda o: (lambda: _ship_data(o)))(_oid)


# ───────────── 신고가 알림용 시계열 (12/15) ─────────────
# 기타 지표도 '마지막 완료 기간이 지난 최고를 넘으면' 텔레그램 신고가 알림을 보냄.
# 이름은 사이트 '신고가 기록'·텔레그램에 그대로 나옴. 판단 규칙은 main._highs 와 같음.
WM_START = {"walmart_samyang": "2024-01", "walmart_medicube": "2026-01", "walmart_nissin": "2025-01", "walmart_anker": "2025-01"}
HIGH_NAMES = ("월마트 글 리뷰", "미국 해상 수입", "스팀 신작 수", "스팀 AI 게임 수", "스팀 AI 비중",
              "로블록스 신작(월)", "로블록스 신규 게임", "로블록스 브레이크아웃", "로블록스 평균 동접")


def _om(metric, skip_est=False):
    return {r["month"]: r["value"] for r in q("SELECT month, value, est FROM other_monthly WHERE metric=? ORDER BY month", (metric,))
            if r["value"] is not None and not (skip_est and r["est"])}


def high_series(oid):
    """[(지표 이름, {기간: 값}, 최소 기간 수, 전고점 하한)] — 전고점이 하한보다 작으면 숫자가 너무 작아 신고가로 안 봄."""
    if oid in WM_BRANDS:   # 월별 글 리뷰 수(판매량 어림값) — 화면 '월별 글 리뷰 수'와 같음
        tbl, st = WM_BRANDS[oid]["tbl"], WM_START.get(oid, "")
        pts = {r["m"]: r["n"] for r in q(f"SELECT substr(day,1,7) AS m, SUM(n) AS n FROM {tbl}_rev GROUP BY m") if r["m"] >= st}
        return [("월마트 글 리뷰", pts, 12, 10)]
    if oid in SHIP:        # 월별 해상 수입 중량(톤) — 화면 '월별 해상 화물 무게'와 같음
        pts = {m: v[2] for m, v in _ship_rows(SHIP[oid][0]).items()}
        two = SHIP_TWO.get(oid)
        if two:   # 두 갈래 합계. 자료가 덜 찬 마지막 달은 뺌
            m2 = _ship_rows(two["key2"])
            pts = {m: v + m2.get(m, [0, 0, 0])[2] for m, v in pts.items() if m < two["asof"][:7]}
        return [("미국 해상 수입", pts, 12, 20)]
    if oid == "steam":
        return [("스팀 신작 수", _om("steam_releases"), 12, 0), ("스팀 AI 게임 수", _om("steam_ai_count"), 12, 0),
                ("스팀 AI 비중", _om("steam_ai_share"), 12, 0)]
    if oid == "roblox":    # 오프패스 월평균은 진행 중인 달(est=1)을 뺌, 로워처는 끝난 주만 들어옴
        return [("로블록스 신작(월)", _om("rbx_offpath", True), 12, 0), ("로블록스 신규 게임", _om("rbx_rw_new"), 12, 0),
                ("로블록스 브레이크아웃", _om("rbx_rw_brk"), 12, 0), ("로블록스 평균 동접", _om("rbx_rw_ccu"), 12, 0)]
    return []


# ───────────── 아마존 블로키 판매 이력(키파 이력, Apify 경유) — app/amazon.py ─────────────
DATA["amazon_blokees"] = amazon.data
REFRESH["amazon_blokees"] = lambda: amazon.refresh()


# ───────────── 바르는 피부약 처방 건수(미국 메디케이드) — app/rx.py ─────────────
DATA["rx_skin"] = rx.data
REFRESH["rx_skin"] = rx.refresh


# ───────────── 틱톡샵 미국 공식 매장 판매량 — app/ttshop.py ─────────────
DATA.update({f"ttshop_{b}": (lambda b=b: ttshop.data(b)) for b in ttshop.SHOPS})
DATA.update({f"echotik_{k}": (lambda k=k: echotik.data(k)) for k in echotik.KW})   # 매장 전체 주간 판매량만(에코틱)


# ───────────── 사이트 접속 순위 (시스코 엄브렐라 상위 100만 주소) ─────────────
"""시스코가 매일 공개하는 '가장 많이 불린 주소 100만 개' 목록에서 정한 사이트들의 순위만 뽑음(키·가입 없음).
- 방문자 수가 아니라 순위. 그 주소를 부른 서로 다른 접속 주소(IP) 수 기준(브라우저 밖 접속도 포함). 숫자가 작을수록 많이 씀.
- 하루 방문자 수(시밀러웹)는 유료 API 뿐이라 순위로 대신함(2026-12-22 조사).
- 하루 파일(약 13MB)은 한 번만 받아 모든 주소를 같이 읽음. 1~2일 뒤에 올라옴(없으면 404).
- 과거: seed/other/web_rank.json — 2019년부터 모든 날. 새 날짜는 DB(other_monthly, metric 'web:주소').
- 요일에 따라 크게 흔들려(회사 접속이 많은 목록) 분기·주 값은 화·수·목의 중앙값으로 냄. 일별 차트만 모든 날.
- 목록 구성이 바뀌면 여러 사이트가 같이 움직임 → 미국 쇼핑 사이트 30곳의 중간 순위(web:_us)를 회색 선으로 같이 보여 줌.
- 주소를 옮긴 회사(온: on-running.com→on.com, 힘스: forhims.com→hims.com, 챗지피티: chat.openai.com→chatgpt.com, 제미나이: bard→gemini.google.com)는 그날 더 높은 순위를 씀.
"""
UMB_URL = "https://s3-us-west-1.amazonaws.com/umbrella-static/top-1m-{d}.csv.zip"
UMB_PAGE = "https://s3-us-west-1.amazonaws.com/umbrella-static/index.html"
WEB = {   # 이름 → 제목, 선[(이름, [주소…], 시작일)]
    "web_muse": {"title": "AI 사이트", "ai": 1, "from": "2023-01", "lines": [
        ("뮤즈", ["muse.ai"], "2026-09-08"),   # 그 전 순위는 같은 주소를 쓰던 다른 서비스라 뺌
        ("챗지피티", ["chatgpt.com", "chat.openai.com"], ""), ("제미나이", ["gemini.google.com", "bard.google.com"], ""),
        ("클로드", ["claude.ai"], ""), ("그록", ["grok.com"], ""), ("딥시크", ["deepseek.com"], ""), ("커서", ["cursor.com"], "")]},
    "web_roblox": {"title": "로블록스", "lines": [("roblox.com", ["roblox.com"], "")]},
    "web_on": {"title": "온", "lines": [("on.com", ["on.com", "on-running.com"], "")]},
    "web_mercari": {"title": "메루카리", "lines": [("mercari.com", ["mercari.com"], ""), ("jp.mercari.com", ["jp.mercari.com"], "")]},
    "web_oura": {"title": "오우라", "lines": [("ouraring.com", ["ouraring.com"], "")]},
    "web_hims": {"title": "힘스앤허스", "lines": [("hims.com", ["hims.com", "forhims.com"], ""), ("forhers.com", ["forhers.com"], "")]},
    "web_nike": {"title": "나이키", "lines": [("nike.com", ["nike.com"], "")]},
    "web_ulta": {"title": "울타뷰티", "lines": [("ulta.com", ["ulta.com"], "")]},
    "web_uniqlo": {"title": "유니클로", "lines": [("uniqlo.com", ["uniqlo.com"], "")]},
}
# 회색 선: 미국 쇼핑 사이트 30곳(차트에 나오는 브랜드는 뺌). 바꾸면 과거 값(_us)도 다시 계산해야 함
WEB_US = ("walmart.com target.com costco.com homedepot.com lowes.com bestbuy.com kohls.com macys.com nordstrom.com gap.com "
          "sephora.com lululemon.com ugg.com crocs.com hoka.com underarmour.com levi.com abercrombie.com ae.com "
          "urbanoutfitters.com victoriassecret.com bathandbodyworks.com wayfair.com etsy.com ebay.com chewy.com "
          "dickssportinggoods.com footlocker.com rei.com petco.com").split()
WEB_DOMS = sorted({a for w in WEB.values() for _, doms, _ in w["lines"] for a in doms})
WEB_OUT = 1000001   # 100만 위 밖
_web_seed = None
_web_lock = threading.Lock()


def _web_hist():
    """seed 의 과거 값: (날짜 목록, {주소: [순위 또는 None]})."""
    global _web_seed
    if _web_seed is None:
        j = json.loads((C.ROOT / "seed" / "other" / "web_rank.json").read_text(encoding="utf-8"))
        _web_seed = (j["dates"], j["ranks"])
    return _web_seed


def parse_umbrella(blob, want):
    """하루 파일(zip) → {주소: 순위}. 목록이 짧으면(깨진 파일) 오류."""
    import io
    import zipfile
    want, out, n = {w.encode() for w in want}, {}, 0
    with zipfile.ZipFile(io.BytesIO(blob)) as z, z.open(z.namelist()[0]) as fh:
        for line in fh:   # 한 줄씩 읽어 메모리를 아낌
            n += 1
            r, _, name = line.strip().partition(b",")
            if name in want:
                out[name.decode()] = int(r)
    if n < 500000:
        raise ValueError(f"순위 목록이 {n}줄뿐 — 파일이 깨졌거나 형식이 바뀌었을 수 있음")
    return out


def refresh_web():
    """마지막으로 확인한 날 다음 날부터 올라와 있는 날까지, 하루 파일 하나로 모든 주소를 채움."""
    import statistics
    if not _web_lock.acquire(blocking=False):
        return {"ok": False, "error": "이미 받는 중"}
    try:
        seen = (q("SELECT value FROM meta WHERE key='other:web:upto'") or [{"value": ""}])[0]["value"]
        day, today, added = dt.date.fromisoformat(max(_web_hist()[0][-1], seen)) + dt.timedelta(days=1), dt.datetime.utcnow().date(), 0
        while day < today:
            r = requests.get(UMB_URL.format(d=day), timeout=120, headers=UA)
            if r.status_code == 404 and (today - day).days <= 4:
                break   # 아직 안 올라옴 → 다음에 다시
            if r.status_code != 404:   # 오래된 404는 그날 파일이 영영 없는 것 → 건너뜀
                r.raise_for_status()
                got = parse_umbrella(r.content, [*WEB_DOMS, *WEB_US])
                for dom in WEB_DOMS:
                    if dom in got:
                        _put(f"web:{dom}", day.isoformat(), float(got[dom]), 0)
                _put("web:_us", day.isoformat(), float(statistics.median([got.get(u, WEB_OUT) for u in WEB_US])), 0)
                added += 1
            _meta("other:web:upto", day.isoformat())
            day += dt.timedelta(days=1)
            time.sleep(1)
        latest = max([_web_hist()[0][-1]] + [r["m"] for r in q("SELECT MAX(month) AS m FROM other_monthly WHERE metric='web:_us'") if r["m"]])
        _meta("other:web:ok", f"{_now()}|{latest}|{added}")
        _meta("other:web:err", "")
        return {"ok": True, "added": added, "latest": latest}
    except Exception as e:
        _meta("other:web:err", f"{_now()}|{type(e).__name__}: {e}"[:300])
        return {"ok": False, "error": str(e)[:200]}
    finally:
        _web_lock.release()


def _web_agg(days):
    """{날짜: 순위(밖이면 WEB_OUT)} → 분기·주(월요일) 중앙값. 화·수·목만 씀."""
    import statistics
    b = {"q": {}, "w": {}}
    for d, v in days.items():
        t = dt.date.fromisoformat(d)
        if t.weekday() not in (1, 2, 3):
            continue
        b["q"].setdefault(f"{d[:4]}-{(t.month - 1) // 3 * 3 + 1:02d}", []).append(v)
        b["w"].setdefault((t - dt.timedelta(days=t.weekday())).isoformat(), []).append(v)
    return {k: {p: round(m) for p, vs in x_.items() if (m := statistics.median(vs)) < WEB_OUT} for k, x_ in b.items()}


def web_data(oid):
    cfg, (dates, hist) = WEB[oid], _web_hist()
    db = {}
    for r in q("SELECT metric, month, value FROM other_monthly WHERE metric LIKE 'web:%'"):
        db.setdefault(r["metric"][4:], {})[r["month"]] = r["value"]
    newdays = [d for d in db.get("_us", {}) if d > dates[-1]]

    def series(doms):   # 그날 더 높은 순위(주소를 옮긴 회사는 이어짐)
        out = {d: min((hist[a][i] or WEB_OUT) for a in doms) for i, d in enumerate(dates)}
        out.update({d: min(db.get(a, {}).get(d, WEB_OUT) for a in doms) for d in newdays})
        return out

    frm = cfg.get("from", "") or dates[0]
    last = max([dates[-1], *newdays])
    d0, d1 = dt.date.fromisoformat(frm if len(frm) == 10 else frm + "-01"), dt.date.fromisoformat(last)
    span = [(d0 + dt.timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]

    def line(days, start=""):   # d: 시작일부터 하루 한 칸(순위 밖·파일 없는 날은 None)
        days = {d: v for d, v in days.items() if d >= start}
        return {**_web_agg(days), "d": [int(v) if (v := days.get(d, WEB_OUT)) < WEB_OUT else None for d in span]}

    lines = [{"n": n, **line(series(doms), st)} for n, doms, st in cfg["lines"]]
    us = {} if cfg.get("ai") else line({**{d: hist["_us"][i] for i, d in enumerate(dates)}, **{d: db["_us"][d] for d in newdays}})
    ok = (q("SELECT value FROM meta WHERE key='other:web:ok'") or [{"value": ""}])[0]["value"]
    err = (q("SELECT value FROM meta WHERE key='other:web:err'") or [{"value": ""}])[0]["value"]
    return {"title": cfg["title"], "ai": bool(cfg.get("ai")), "from": frm, "d0": span[0], "lines": lines, "us": us, "last": last,
            "updated": ok.split("|")[0] if ok else "", "error": err, "source": UMB_PAGE}


for _oid in WEB:
    REFRESH[_oid] = refresh_web
    DATA[_oid] = (lambda o: (lambda: web_data(o)))(_oid)
