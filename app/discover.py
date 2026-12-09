"""'추가 후보' 찾기: 아직 추적하지 않는데 뜨는 브랜드·제품·성분.

서버가 매주 직접 도는 출처(무료):
- related : 구글 트렌드 '급상승 연관 검색어'(추적 키워드마다, 최근 3개월)
- gdaily  : 구글 트렌드 '지금 뜨는 검색어' RSS(미국·일본·한국) — 한 주에 여러 날 잡힌 것만(뉴스 한 방 거름)
- reddit  : 추적 중인 커뮤니티 글 제목에서 최근 2주 갑자기 많이 나온 낱말
- youtube : 모아 둔 유튜브 영상 제목에서 최근 30일 갑자기 많이 나온 낱말
- pinterest: 핀터레스트 급상승 검색어
- wiki    : 위키백과 조회수 급증(다른 출처에서 잡힌 후보를 확인하는 용도)
Claude가 매주 올리는 출처(/api/trend_cands POST): tickertrends · amazon · export · tiktok · naver 등.
"""
import datetime as dt
import json
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter

import requests

from .db import q, x

WEAK = {"pinterest", "gdaily", "wiki", "youtube", "reddit"}   # 일반어·뉴스가 많아 혼자서는 후보로 안 띄움(다른 출처 확인용)
W = {"related": 3, "gdaily": 1, "reddit": 2, "youtube": 2, "pinterest": 2, "wiki": 1,
     "tickertrends": 3, "amazon": 4, "export": 5, "tiktok": 2, "naver": 2, "x": 1}
NAME = {"related": "구글 연관 급상승", "gdaily": "구글 오늘의 검색어", "reddit": "레딧 언급 급증", "youtube": "유튜브 제목 급증",
        "pinterest": "핀터레스트 급상승", "wiki": "위키백과 조회 급증", "tickertrends": "TickerTrends 급상승",
        "amazon": "아마존 순위 급등", "export": "한국 수출 급증", "tiktok": "틱톡 화제", "naver": "네이버 급상승", "x": "X 화제"}
UA = {"User-Agent": "Mozilla/5.0 (TrendSamurai personal research)"}

STOP = set("""a an the and or of to in on for with from by at as is are was were be been it its this that these those my your our
their his her i you we they me us them what which who how why when where not no yes vs v new best top review reviews
unboxing haul vlog video shorts short official trailer full part episode ep live day week month year today 2023 2024 2025 2026 2027
how to tutorial routine skincare makeup beauty products product buy try trying tried first look test honest worth
korean japanese japan korea usa us uk free sale deal deals price cheap shop store amazon tiktok youtube reddit
recommend recommendations help question advice anyone does do did can should would could will just really very
good bad love like hate need want get got make made using use used vs about after before more most less some any
all every one two three only also still even much many way thing things people time back out up down off over
here there now then so if but because than too into your mine yours ours am pm get gets got new old men women
girl boy kids kid baby man woman guy guys""".split())


def _nz(t):
    return re.sub(r"[^0-9a-z가-힣ぁ-ヿ一-鿿]+", " ", re.sub(r"['’]", "", (t or "").lower())).strip()   # kohl's → kohls


def tracked():
    """추적 중인 이름·표기(띄어쓰기 없앤 형태 포함) — 이미 있는 건 후보에서 뺌."""
    s = set()
    for r in q("SELECT name FROM keywords UNION SELECT term FROM variants"):
        n = _nz(r[0])
        s.add(n)
        s.add(n.replace(" ", ""))
    return s


def _known(term, tr):
    n = _nz(term)
    if not n or n in tr or n.replace(" ", "") in tr:
        return True
    p = f" {n} "
    return any(len(t) >= 3 and f" {t} " in p for t in tr)   # 'nintendo switch 2 deals'처럼 추적 이름이 통째로 들어 있으면 이미 보는 것


JUNK = set("""how what when where why who which cuando porque como donde dia de para del la el los las le les des du und der die das
code codes location locations deal deals sale black friday cyber monday advent calendar calendario calendrier adventskalender
kalendarz adwentowy christmas halloween gift gifts coupon promo near me login price prices release date chapters chapter map
cheat cheats walkthrough wiki list vs meaning stock vlogmas film set studio academy episode season trailer movie
unboxing review haul""".split())


def _brandish(term):
    """후보로 쓸 만한 모양: 1~3낱말, 질문·쇼핑 행사·장소 같은 말 없음."""
    w = _nz(term).split()
    return 1 <= len(w) <= 3 and not any(t in JUNK for t in w)


def _grams(title):
    w = [t for t in _nz(title).split() if not t.isdigit()]
    out = {t for t in w if len(t) >= 4 and t not in STOP}
    out |= {f"{a} {b}" for a, b in zip(w, w[1:]) if a not in STOP and b not in STOP and len(a) >= 3 and len(b) >= 3}
    return out


def _spikes(recent, base, n_recent, n_base, min_n=8, k=3.0):
    """recent·base: Counter(낱말→글 수). 글 1개당 비율로 비교해 k배 넘게 늘고 min_n번 넘게 나온 낱말."""
    out = []
    for t, c in recent.items():
        if c < min_n:
            continue
        r0 = c / max(n_recent, 1)
        rb = (base.get(t, 0) + 1) / max(n_base, 1)
        if r0 >= k * rb:
            out.append((t, c, round(r0 / rb, 1)))
    # 두 낱말짜리가 있으면 그 안의 한 낱말은 뺌(중복)
    big = {t for t, _, _ in out if " " in t}
    out = [o for o in out if " " in o[0] or not any(o[0] in b.split() for b in big)]
    return sorted(out, key=lambda o: -o[1] * o[2])[:30]


# ── 출처별 ───────────────────────────────────────────
def src_related(limit=40):
    """추적 키워드 중 인기 순 limit개 → 구글 트렌드 급상승 연관 검색어."""
    from pytrends.request import TrendReq
    p = TrendReq(hl="en-US", tz=0, timeout=(10, 30))
    ks = [r["name"] for r in q("SELECT k.name FROM keywords k LEFT JOIN krank r ON r.keyword_id=k.id "
                               "ORDER BY IFNULL(r.rank, 9999) LIMIT ?", (limit,))]
    out = []
    for k in ks:
        try:
            p.build_payload([k], timeframe="today 3-m")
            rq = (p.related_queries().get(k) or {}).get("rising")
        except Exception as e:
            print("discover related:", k, type(e).__name__, flush=True)
            time.sleep(60)
            continue
        if rq is not None:
            for _, row in rq.head(10).iterrows():
                v = row["value"]
                if v < 250:   # 조금 오른 건 빼고(+250% 이상·급등만)
                    continue
                out.append((row["query"], f"{k} 연관 +{v}%" if v < 5000 else f"{k} 연관 급등(Breakout)", {"from": k, "pct": int(v)}))
        time.sleep(20)
    return out


def src_gdaily():
    """미국·일본·한국 '지금 뜨는 검색어' RSS를 매일 저장해 두고, 최근 7일 중 3일 넘게 나온 것만."""
    today = dt.date.today().isoformat()
    for geo in ("US", "JP", "KR"):
        try:
            r = requests.get(f"https://trends.google.com/trending/rss?geo={geo}", headers=UA, timeout=30)
            items = [i.findtext("title") for i in ET.fromstring(r.content).iter("item")]
        except Exception as e:
            print("discover gdaily:", geo, type(e).__name__, flush=True)
            continue
        raw = (q("SELECT value FROM meta WHERE key='gdaily'") or [{"value": "{}"}])[0]["value"]
        log = json.loads(raw)
        log.setdefault(today, {})[geo] = [t for t in items if t]
        log = {d: v for d, v in log.items() if d >= (dt.date.today() - dt.timedelta(days=8)).isoformat()}
        x("INSERT OR REPLACE INTO meta VALUES('gdaily',?,?)", (json.dumps(log, ensure_ascii=False), time.time()))
    log = json.loads((q("SELECT value FROM meta WHERE key='gdaily'") or [{"value": "{}"}])[0]["value"])
    days = Counter()
    for d, by in log.items():
        for t in {t.lower() for ts in by.values() for t in ts}:
            days[t] += 1
    return [(t, f"7일 중 {n}일 '지금 뜨는 검색어'", {"days": n}) for t, n in days.items() if n >= 3]


def src_youtube():
    """모아 둔 유튜브 영상 제목: 최근 30일 vs 그 전 120일."""
    d30 = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    d150 = (dt.date.today() - dt.timedelta(days=150)).isoformat()
    rec, base, nr, nb, chans = Counter(), Counter(), 0, 0, {}
    for r in q("SELECT DISTINCT video_id, published, title, channel FROM yt_videos WHERE published>=?", (d150,)):
        g = _grams(r["title"])
        if r["published"] >= d30:
            rec.update(g); nr += 1
            for t in g:
                chans.setdefault(t, set()).add(r["channel"])
        else:
            base.update(g); nb += 1
    rec = Counter({t: c for t, c in rec.items() if len(chans.get(t, ())) >= 6})   # 채널 6곳 넘게서 나온 말만(한 채널 연재물 거름)
    return [(t, f"유튜브 제목 30일 {c}회 · 평소의 {k}배", {"n": c, "x": k}) for t, c, k in _spikes(rec, base, nr, nb, 10)]


def src_reddit(subs=12):
    """추적 중인 커뮤니티(많이 쓰는 순 subs개) 글 제목: 최근 14일 vs 그 전 6주(창마다 최대 300개 글)."""
    from .sources import arctic
    names = [r["name"] for r in q("SELECT name, COUNT(*) n FROM subreddits GROUP BY lower(name) ORDER BY n DESC LIMIT ?", (subs,))]
    now = int(time.time())
    rec, base, nr, nb = Counter(), Counter(), 0, 0
    for s in names:
        for w in range(4):
            a, b = now - (w + 1) * 14 * 86400, now - w * 14 * 86400
            got, after = [], a
            for _ in range(3):
                try:
                    ps = arctic.list_posts(s, after, b) or []
                except Exception:
                    break
                got += ps
                if len(ps) < 100:
                    break
                after = int(ps[-1]["created_utc"]) + 1
            for p in got:
                g = _grams(p.get("title", ""))
                if w == 0:
                    rec.update(g); nr += 1
                else:
                    base.update(g); nb += 1
            time.sleep(1)
    return [(t, f"레딧 제목 2주 {c}회 · 평소의 {k}배", {"n": c, "x": k}) for t, c, k in _spikes(rec, base, nr, nb, 8)]


def src_pinterest():
    """핀터레스트 미국 급상승 검색어(공개 '트렌드' 화면 목록). 일반어(네일·배경화면)가 많아 다른 출처 확인용으로만 씀."""
    end = (dt.date.today() - dt.timedelta(days=(dt.date.today().weekday() + 1) % 7 + 7)).isoformat()
    out = {}
    for preset in (1, 3):
        try:
            r = requests.get("https://trends.pinterest.com/top_trends_filtered/", timeout=30,
                             headers={**UA, "Referer": "https://trends.pinterest.com/", "Accept": "application/json, text/plain, */*"},
                             params={"lookbackWindow": 2, "endDate": end, "country": "US", "trendsPreset": preset, "numTermsToReturn": 50,
                                     "rankingMethod": 2, "interests": "", "ageBuckets": "", "genders": "", "keyword": "",
                                     "normalizeAgainstGroup": "false"})
            rows = r.json().get("values", [])
        except Exception as e:
            print("discover pinterest:", type(e).__name__, flush=True)
            continue
        for it in rows:
            y = (it.get("yoy_change") or {}).get("value")
            if it.get("term") and y and y >= 100:
                out[it["term"]] = (it["term"], f"핀터레스트 급상승 · 1년 +{int(y)}%", {"yoy": y})
    return list(out.values())


def wiki_growth(term):
    """위키백과 영어 문서 월 조회수: 지난달 / 그 전 3달 평균. 문서 없으면 None."""
    today = dt.date.today().replace(day=1)
    end = today - dt.timedelta(days=1)
    start = (end.replace(day=1) - dt.timedelta(days=92)).replace(day=1)
    title = "_".join(w[:1].upper() + w[1:] for w in term.split())
    try:
        r = requests.get(f"https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
                         f"{requests.utils.quote(title)}/monthly/{start:%Y%m%d}00/{end:%Y%m%d}00", headers=UA, timeout=20)
        v = [i["views"] for i in r.json().get("items", [])]
    except Exception:
        return None
    if len(v) < 2 or v[-1] < 3000:
        return None
    prev = sum(v[:-1]) / len(v[:-1])
    return v[-1], round(v[-1] / max(prev, 1), 1)


# ── 저장·점수 ─────────────────────────────────────────
def save(src, rows, companies=None):
    """rows = [(검색어, 설명, 숫자들)] → trend_cands에 합침(이미 추적·넘긴 건 뺌)."""
    tr, now, n = tracked(), dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), 0
    for term, desc, extra in rows:
        term = _nz(term)
        if len(term) < 3 or _known(term, tr) or not _brandish(term):
            continue
        old = q("SELECT sources, status, companies FROM trend_cands WHERE term=?", (term,))
        if old and old[0]["status"] in ("dismissed", "added"):
            continue
        srcs = json.loads(old[0]["sources"]) if old else {}
        srcs[src] = {"desc": desc, "at": now, **(extra or {})}
        comp = (companies or {}).get(term) if isinstance(companies, dict) else companies
        x("INSERT INTO trend_cands(term, sources, companies, first_seen, last_seen, status, score) VALUES(?,?,?,?,?,'new',0) "
          "ON CONFLICT(term) DO UPDATE SET sources=excluded.sources, last_seen=excluded.last_seen, "
          "companies=COALESCE(excluded.companies, trend_cands.companies)",
          (term, json.dumps(srcs, ensure_ascii=False), comp or (old[0]["companies"] if old else None), now, now))
        n += 1
    rescore()
    return n


def rescore():
    """출처 무게 합 + 여러 출처에서 동시에 잡히면 가산. 3주 넘은 출처는 빼고 셈."""
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=21)).isoformat()
    for r in q("SELECT term, sources FROM trend_cands WHERE status='new'"):
        s = {k: v for k, v in json.loads(r["sources"]).items() if v.get("at", "") >= cut}
        sc = sum(W.get(k, 1) for k in s) + 3 * max(0, len(s) - 1)
        x("UPDATE trend_cands SET score=? WHERE term=?", (sc, r["term"]))


def run(only=None):
    """서버 쪽 출처 전부 한 번(주 1회). 출처 하나가 실패해도 나머지는 계속. 출처별 결과는 meta discover_stats."""
    stats = {}
    for name, fn in (("gdaily", src_gdaily), ("youtube", src_youtube), ("pinterest", src_pinterest),
                     ("reddit", src_reddit), ("related", src_related)):
        if only and name not in only:
            continue
        try:
            rows = fn()
            stats[name] = {"found": len(rows), "saved": save(name, rows), "sample": [r[0] for r in rows[:8]]}
        except Exception as e:
            stats[name] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
        x("INSERT OR REPLACE INTO meta VALUES('discover_stats',?,?)", (json.dumps(stats, ensure_ascii=False), time.time()))
    if only:
        return
    # 위키백과: 점수 높은 후보 40개만 확인
    for r in q("SELECT term FROM trend_cands WHERE status='new' ORDER BY score DESC LIMIT 40"):
        g = wiki_growth(r["term"])
        if g and g[1] >= 1.5:
            save("wiki", [(r["term"], f"위키백과 지난달 {g[0]:,}회 · 이전의 {g[1]}배", {"views": g[0], "x": g[1]})])
        time.sleep(1)
    x("INSERT OR REPLACE INTO meta VALUES('discover_run',?,?)", (dt.date.today().isoformat(), time.time()))
