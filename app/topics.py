"""구글 '주제': 표기·언어가 달라도 같은 브랜드를 찾은 검색을 다 합친 것(구글 트렌드 화면에서 '주제'로 고르는 것).

검색어 하나(예: la roche posay)만 세면 다른 표기(라로슈포제, larocheposay, ラロッシュポゼ…)가 빠져 구글 화면과 크기가 달랐음(12/22).

1) 후보: 키워드마다 구글 트렌드 검색창이 내놓는 주제를 한 번 받아 topics 표에 저장(값 요청과 다른 가벼운 주소).
2) 고르기: 사람이 확인한 seed/topics.json 이 먼저(null = 맞는 주제가 없어 검색어를 씀). 거기 없는 새 키워드는 이름이 똑같고 종류가 맞을 때만.
3) 바꾸기: 자료(구글·유튜브·쇼핑 × 나라 × 주간·월별)마다 주제 값을 통째로 받은 뒤, 검색어 값과 견줘 이상 없으면 그 자료를 한 번에 바꿈(gbasis).
   한 선에 두 기준이 섞이지 않음. 옛 검색어 값은 trends_w_term·trends_term 에 남김.
4) 0으로 뚝 끊기거나 갑자기 튀는 주제는 topic_bad 에 적고 검색어를 그대로 씀.
"""
import json
import re
import threading
import time
import unicodedata

from . import spike
from .config import ROOT
from .db import q, x
from .sources import trends

SEED = ROOT / "seed" / "topics.json"
GTERMS = ROOT / "seed" / "google_terms.json"   # 구글(검색·유튜브·쇼핑)에만 쓰는 검색어: 딴 뜻이 섞이는 이름은 빼기(rhode -island)로
GAP = 8
SPIKE = ("2026-03-15", "2026-07-05")   # 상관없는 키워드가 같이 튄 구간 → 견줄 때 뺌
WEEKLY = [("web", "WW", 0), ("youtube", "WW", 1), ("web", "US", 3), ("youtube", "US", 3), ("froogle", "WW", 4)]
MONTHLY = [("web", "WW", 6), ("youtube", "WW", 6), ("web", "US", 6), ("youtube", "US", 6)]
OK_TYPE = re.compile(r"^topic$|compan|brand|corporation|store|retail|chain|game|toy|character|product|software|cosmetic|skin ?care|manufactur|drink|food|noodle|restaurant|franchise|medication|clothing|footwear|website|app\b|platform|^주제$|회사|기업|브랜드|체인|화장품", re.I)
AUTO = True   # seed/topics.json 에 없는(새로 넣은) 키워드는 이름이 똑같은 주제를 저절로 고름. 이상하면 check·narrow 가 걸러 검색어로 되돌림
_C = {"t": 0.0, "mid": {}, "bad": set()}


def init():
    x("CREATE TABLE IF NOT EXISTS topics(name TEXT PRIMARY KEY, cands TEXT, at REAL)")
    x("CREATE TABLE IF NOT EXISTS gbasis(keyword_id INTEGER, gprop TEXT, geo TEXT, kind TEXT, mid TEXT, at REAL, PRIMARY KEY(keyword_id,gprop,geo,kind))")
    x("CREATE TABLE IF NOT EXISTS topic_bad(keyword_id INTEGER, gprop TEXT, geo TEXT, kind TEXT, mid TEXT, why TEXT, at REAL, PRIMARY KEY(keyword_id,gprop,geo,kind,mid))")
    x("CREATE TABLE IF NOT EXISTS trends_w_term AS SELECT * FROM trends_w WHERE 0")
    x("CREATE TABLE IF NOT EXISTS trends_term AS SELECT * FROM trends WHERE 0")
    x("CREATE INDEX IF NOT EXISTS i_trends_w_term ON trends_w_term(keyword_id,gprop,geo)")
    x("CREATE INDEX IF NOT EXISTS i_trends_term ON trends_term(batch)")


# ── 고르기 ──────────────────────────────────────────────
def _norm(s):
    s = "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))
    return re.sub(r"[^0-9a-z가-힣ぁ-ヿ一-鿿]", "", unicodedata.normalize("NFKC", s))


def _auto(name, cands):
    for t in cands if AUTO else []:
        if _norm(t["title"]) == _norm(name) and OK_TYPE.search(t["type"] or ""):
            return t["mid"]
    return None


def _pick(kid, first, cands, bad):
    """고른 주제가 이상했으면(topic_bad) 다음 것: 적어 둔 다른 주제(seed 네 번째 칸) → 이름이 똑같은 다른 주제. 다 이상하면 검색어."""
    more = list(first[3]) if len(first) > 3 else []
    more += [t["mid"] for t in cands if _norm(t["title"]) == _norm(first[1]) and OK_TYPE.search(t["type"] or "") and " in " not in (t["type"] or "")]
    for m in list(dict.fromkeys([first[0]] + more))[:5]:
        if (kid, "web", "WW", "W", m) not in bad:
            return m
    return first[0]


def _load(force=False):
    if force or time.time() - _C["t"] > 60:
        try:
            seed = json.loads(SEED.read_text("utf8"))
        except (OSError, ValueError):
            seed = {}
        try:
            gt = json.loads(GTERMS.read_text("utf8"))
        except (OSError, ValueError):
            gt = {}
        mid, bad = {}, {tuple(r) for r in q("SELECT keyword_id,gprop,geo,kind,mid FROM topic_bad")}
        ask = {}   # 다르게 불러 찾은 후보(lancôme 등): 고른 주제가 이상할 때 이름이 똑같은 것을 다음으로 써 봄
        for r in q("SELECT name, cands FROM topics WHERE name LIKE '% ← %'"):
            ask.setdefault(r["name"].split(" ← ")[0], []).extend(json.loads(r["cands"] or "[]"))
        for r in q("SELECT k.id, k.name, t.cands FROM keywords k LEFT JOIN topics t ON t.name=k.name"):
            n = r["name"]
            cs = json.loads(r["cands"] or "[]") + ask.get(n, [])
            mid[n] = (_pick(r["id"], seed[n], cs, bad) if seed[n] else None) if n in seed else _auto(n, cs)
        _C.update(t=time.time(), mid=mid, seed=seed, bad=bad, gt=gt,
                  name={r["id"]: r["name"] for r in q("SELECT id, name FROM keywords")})
    return _C


def gterms(name):
    """구글에만 쓰는 검색어(seed/google_terms.json). 없으면 []: 표기(variants)를 씀."""
    return list(_load().get("gt", {}).get(name, []))


def mid(name):
    return _load()["mid"].get(name)


def name(kid):
    return _load()["name"].get(kid, "")


def use(kid, gprop, geo, kind="W"):
    """이 자료를 주제로 받을 거면 그 주제 번호, 아니면 None(검색어)."""
    c = _load()
    m = c["mid"].get(c["name"].get(kid))
    return m if m and (kid, gprop, geo, kind, m) not in c["bad"] else None


def live(kid, gprop, geo, kind="W"):
    r = q("SELECT mid FROM gbasis WHERE keyword_id=? AND gprop=? AND geo=? AND kind=?", (kid, gprop, geo, kind))
    return r[0]["mid"] if r else None


def set_bad(kid, gprop, geo, kind, m, why):
    x("INSERT OR REPLACE INTO topic_bad VALUES(?,?,?,?,?,?,?)", (kid, gprop, geo, kind, m, why, time.time()))
    print("topics bad:", _load()["name"].get(kid), gprop, geo, kind, why, flush=True)
    _load(True)


# ── 검색어 값과 견주기 ─────────────────────────────────────
VAGUE = {"2nd street", "cava", "celsius", "citizen watch", "coach", "equinox gym", "glock", "gu", "hims", "matcha", "monster energy", "on running",
         "rhode", "round one", "salomon", "squishies", "steam", "suppressor", "the ordinary", "yeti", "kindal", "pocky", "ruger", "seiko", "workman", "refa", "tirtir", "tuya", "kose"}   # 다른 뜻이 섞인 검색어: 주제가 더 작은 게 맞음
NARROW = 0.85   # 주제는 검색어를 품는 것이라 더 작으면 엉뚱하거나 좁은 주제


def narrow(name, z):
    """주제 크기 ÷ 검색어 크기(z)가 너무 작으면 까닭."""
    return f"검색어의 {z:.0%}뿐인 좁은 주제" if z is not None and name not in VAGUE and z < NARROW else ""


def _step(v, r, ks, wk):
    """한두 주 사이 크게 뛴(꺾인) 뒤 그 높이가 이어지는 곳. r(검색어)이 있으면 검색어에는 없는 뜀만."""
    n, gap, lim = (8, 2, 2.0) if wk else (3, 1, 2.0)
    if not r:
        lim = 3.0
    m = sum(v) / len(v) or 1
    e = max(0.15, 1.5 * min((y for y in v if y > 0), default=0) / m)   # 작은 값은 반올림돼 계단처럼 보임 → 눈금이 거칠면 둔하게
    d = lambda s: (lambda t: [y / t + e for y in s])(sum(s) / len(s) or 1)
    a, b = d(v), d(r) if r else None
    avg = lambda s, i: sum(s[i:i + n]) / n
    for i in range(0, len(a) - 2 * n - gap + 1):
        z = avg(a, i + n + gap) / avg(a, i)
        if b:
            z /= avg(b, i + n + gap) / avg(b, i)
        if z > lim or z < 1 / lim:
            return f"{ks[i + n + gap // 2][:7]}쯤 갑자기 {'뜀' if z > 1 else '꺾임'}"
    return ""


def late(new, old):
    """구글이 늦게 만든 주제인가(아누아·라부부 등: 앞은 통째로 0, 어느 주부터 검색어와 나란히 감). → (시작한 주나 달, 주제 ÷ 검색어) 또는 None."""
    ks = sorted(k for k in new if k in old)
    wk = bool(ks) and len(ks[0]) == 10
    need, pre, n = (20, 5, 4) if wk else (6, 2, 1)
    if len(ks) < need + pre:
        return None
    out = lambda k: SPIKE[0][:len(k)] <= k <= SPIKE[1][:len(k)]
    tail = [k for k in ks if not out(k)][-need:]
    so = sum(old[k] for k in tail)
    r = sum(new[k] for k in tail) / so if so else 0
    if r <= 0:
        return None
    ok = [sum(new[k] for k in ks[i:i + n]) >= 0.5 * r * sum(old[k] for k in ks[i:i + n]) for i in range(len(ks) - n + 1)]
    i = max((j + 1 for j, v in enumerate(ok) if not v), default=0)   # 여기서부터는 끝까지 검색어와 나란함
    while 0 < i < len(ks) - 1 and new[ks[i]] < 0.5 * r * old[ks[i]]:   # 묶음 평균에 가려진 앞의 0 은 빼고 시작
        i += 1
    if i < pre or len(ks) - i < need:
        return None
    a, b = sum(new[k] for k in ks[:max(1, i - 8)]), sum(old[k] for k in ks[:max(1, i - 8)])
    if b <= 0 or a / b > 0.1 * r:   # 앞에 찾은 사람이 아예 없었거나(채울 것 없음), 0이 아니라 작게라도 재던 주제(늦게 생긴 게 아님)
        return None
    use = [k for k in ks[i:] if not out(k)]
    so = sum(old[k] for k in use)
    return (ks[i], sum(new[k] for k in use) / so) if so else None


def join(new, old):
    """늦게 생긴 주제면 생기기 전 구간을 검색어 값 × 비율로 채움(안 그러면 예전이 통째로 0). 아니면 그대로."""
    a = late(new, old)
    return {k: old[k] * a[1] if k < a[0] and k in old else v for k, v in new.items()} if a else new


def check(new, old):
    """주제 값(new)이 이상하면 까닭, 괜찮으면 ''. old: 견줄 검색어 값(없으면 주제 값만 보고 더 느슨하게). 둘 다 {주나 달: 값}."""
    ks = sorted(k for k in new if not SPIKE[0][:len(k)] <= k <= SPIKE[1][:len(k)])
    wk = bool(ks) and len(ks[0]) == 10
    if not ks:
        return "값이 거의 0"
    nv = [new[k] for k in ks]
    tail = nv[-104:] if wk else nv[-24:]
    zn = sum(1 for v in tail if not v) / len(tail)
    com = [k for k in ks if k in old]
    if len(com) < (60 if wk else 24) or not any(old[k] for k in com):
        if zn > 0.5:
            return "값이 거의 0"
        lead = next((i for i, v in enumerate(nv) if v), 0)
        aft = nv[lead + 1:lead + 9]
        if lead >= (26 if wk else 6) and aft and sum(aft) / len(aft) > 0.3 * sum(nv[lead:]) / len(nv[lead:]):
            return f"{ks[lead][:7]}쯤 0에서 갑자기 생김"
        return _step(nv, None, ks, wk)
    mo = sum(old[k] for k in com) / len(com)
    mn = sum(new[k] for k in com) / len(com)
    if mn <= 0 or mo <= 0:
        return "값이 거의 0"
    vs = sorted({0.0, *new.values()})
    unit = min(max(0.3, min(b - a for a, b in zip(vs, vs[1:]))), vs[1])   # 구글이 매긴 가장 작은 눈금. 여럿을 같이 물으면 작은 값은 반올림돼 0이 됨 → 검색어로 봐서 눈금보다 커야 할 때만 '빔'
    gone = lambda k: new[k] <= 0.02 * mn and old[k] / mo * mn > 3 * unit
    last = com[-104 if wk else -24:]
    if sum(1 for k in last if gone(k)) / len(last) > 0.3:
        return "값이 거의 0"
    run = []
    for k in com + [None]:   # 검색어는 계속 있는데 주제만 0인 구간(중간에 끊김 · 앞이 통째로 빔)
        if k and gone(k):
            run.append(k)
            continue
        if len(run) >= (5 if wk else 2):
            return f"{run[0][:7]}쯤부터 0"
        run = []
    why = _step([new[k] for k in com], [old[k] for k in com], com, wk)
    if why:
        return why
    if wk and len(spike.lone_spikes(nv)) >= 3 + len(spike.lone_spikes([old[k] for k in com])):
        return "혼자 튀는 주가 많음"
    return ""


def ref(kid, gprop, geo, kind="W"):
    """견줄 검색어 값: 아직 검색어면 지금 값, 주제로 바꿨으면 따로 남긴 값, 둘 다 없으면 크기 비교 때 같이 받은 검색어 값."""
    if name(kid) in VAGUE:   # 검색어에 다른 뜻이 섞여 모양이 다른 게 당연함 → 주제 값만 보고 더 느슨하게
        return {}
    lv = live(kid, gprop, geo, kind)
    if kind == "W":
        out = {r["week"]: r["value"] for r in q(f"SELECT week, value FROM {'trends_w_term' if lv else 'trends_w'} WHERE keyword_id=? AND gprop=? AND geo=? AND partial=0", (kid, gprop, geo))}
        if len(out) < 60:
            from . import joint
            out = joint.graph(geo if gprop == "web" else f"{gprop}:{geo}")["shape"].get(name(kid)) or out
        return out
    out = {}
    for r in q(f"SELECT month, value FROM {'trends_term' if lv else 'trends'} WHERE batch=?", (f"{kid}:{gprop}:{geo}",)):
        out[r["month"]] = out.get(r["month"], 0) + r["value"]
    return out


def revert(kid, gprop, geo, kind="W"):
    """주제로 바꿨던 자료를 검색어 값으로 되돌림. 남긴 검색어 값이 없으면 비워 두고 다시 받게 함(크기 비교 때 받은 검색어 값이 있으면 먼저 채움)."""
    from . import joint
    key = (kid, gprop, geo)
    x("BEGIN")
    if kind == "W":
        x("DELETE FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=?", key)
        x("INSERT INTO trends_w SELECT * FROM trends_w_term WHERE keyword_id=? AND gprop=? AND geo=?", key)
    else:
        b = f"{kid}:{gprop}:{geo}"
        x("DELETE FROM trends WHERE batch=?", (b,))
        x("INSERT INTO trends SELECT * FROM trends_term WHERE batch=?", (b,))
    x("DELETE FROM gbasis WHERE keyword_id=? AND gprop=? AND geo=? AND kind=?", (*key, kind))
    x("COMMIT")
    if kind == "W" and gprop == "web" and geo in joint.GEOS:
        s = joint.graph(geo, True)["shape"].get(name(kid))
        if s:
            joint.fill_missing({"geo": geo, "series": {name(kid): s}})


def recheck():
    """이미 주제로 바꾼 자료를 지금 검사 기준으로 다시 봄(기준을 고쳤을 때 서버가 켜지면 한 번)."""
    from . import joint
    n = 0
    for r in [dict(r) for r in q("SELECT * FROM gbasis")]:
        k = (r["keyword_id"], r["gprop"], r["geo"], r["kind"])
        if k[3] == "W":
            new = {v["week"]: v["value"] for v in q("SELECT week, value FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=? AND partial=0", k[:3])}
        else:
            new = {v["month"]: v["value"] for v in q("SELECT month, value FROM trends WHERE batch=? AND partial=0", ("%s:%s:%s" % k[:3],))}
        why = check(new, ref(*k))
        if not why and k[3] == "W":
            why = narrow(name(k[0]), joint.ratio(k[2] if k[1] == "web" else f"{k[1]}:{k[2]}", name(k[0])))
        if why:
            set_bad(*k, r["mid"], why)
            revert(*k)
            n += 1
    if n:
        print("topics recheck: 되돌림", n, flush=True)


def switch(kid, gprop, geo, kind, m, last=None):
    """이 자료를 주제로 바꿈: 옛 검색어 값은 따로 남기고(이미 있으면 그대로), 바뀌는 순간의 신고가는 알리지 않게 표시."""
    if kind == "W":
        if not q("SELECT 1 FROM trends_w_term WHERE keyword_id=? AND gprop=? AND geo=? LIMIT 1", (kid, gprop, geo)):
            x("INSERT INTO trends_w_term SELECT * FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=?", (kid, gprop, geo))
        if last and geo in ("WW", "JP") and gprop in ("web", "youtube"):
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"gquiet:{kid}:{'구글 검색' if gprop == 'web' else '유튜브 검색'}", last, time.time()))
    else:
        b = f"{kid}:{gprop}:{geo}"
        if not q("SELECT 1 FROM trends_term WHERE batch=? LIMIT 1", (b,)):
            x("INSERT INTO trends_term SELECT * FROM trends WHERE batch=?", (b,))
    x("INSERT OR REPLACE INTO gbasis VALUES(?,?,?,?,?,?)", (kid, gprop, geo, kind, m, time.time()))


def quiet(kid, metric, at):
    """기준이 막 바뀌어 생긴 신고가인가(텔레그램에 새 소식으로 보내지 않음)."""
    if metric not in ("구글 검색", "유튜브 검색"):
        return False
    r = q("SELECT value FROM meta WHERE key=?", (f"gquiet:{kid}:{metric}",))
    return bool(r and at <= r[0]["value"])


# ── 순서: 메디큐브 차트에 같이 나오는 것 → 뷰티 → 나머지 ─────────────
def _first():
    out = ["medicube", "la roche posay", "beauty of joseon"]
    for r in q("SELECT data FROM joint_req WHERE geo='WW'"):
        s = list(json.loads(r["data"])["series"])
        if "medicube" in s:
            out += s
    return set(out)


def _new_terms(c):
    """구글에만 쓰는 검색어(google_terms.json)를 새로 정했거나 고친 키워드 번호. 한 번만 나옴."""
    out = set()
    for kid, n in c["name"].items():
        g = json.dumps(c["gt"][n], ensure_ascii=False) if n in c["gt"] else ""
        old = q("SELECT value FROM meta WHERE key=?", (f"gterm:{kid}",))
        if g != (old[0]["value"] if old else ""):
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"gterm:{kid}", g, time.time()))
            out.add(kid)
    return out


def enqueue():
    """아직 검색어인 자료를 주제로 받을 줄 세우기. 이미 줄에 있으면 순서만 앞당김."""
    from . import worker
    x("DELETE FROM topic_bad WHERE at<? AND why NOT LIKE '%좁은 주제' AND NOT EXISTS (SELECT 1 FROM gbasis b WHERE b.keyword_id=topic_bad.keyword_id AND b.gprop=topic_bad.gprop "
      "AND b.geo=topic_bad.geo AND b.kind=topic_bad.kind)", (time.time() - 60 * 86400,))   # 막 생긴 주제(닥터엘시아·셀리맥스)는 자료가 쌓이면 쓸 수 있음 → 두 달마다 다시 봄
    c = _load(True)
    done = {(r["keyword_id"], r["gprop"], r["geo"], r["kind"]): r["mid"] for r in q("SELECT * FROM gbasis")}
    ja = {int(r["key"][3:]) for r in q("SELECT key FROM meta WHERE key GLOB 'ja:[0-9]*'")}
    med, n = _first(), 0
    again = _new_terms(c)
    x("BEGIN")   # 다 세운 뒤 한꺼번에 보이게(먼저 들어간 것부터 하나씩 나가면 묶어 받지 못함)
    for k in q("SELECT id, name, category FROM keywords"):
        m = c["mid"].get(k["name"])
        if not m and k["id"] not in again:
            continue
        jobs = [(g, r, p, "W") for g, r, p in WEEKLY] + [(g, r, p, "M") for g, r, p in MONTHLY]
        if k["id"] in ja:
            jobs += [("web", "JP", 1, "W"), ("youtube", "JP", 1, "W")]
        for g, r, p, kind in jobs:
            if not m or done.get((k["id"], g, r, kind)) == m or (k["id"], g, r, kind, m) in c["bad"]:   # 주제로 받을 일이 없음: 구글 검색어를 새로 정했을 때만 한 번 다시 받음
                if k["id"] not in again or r == "JP" or m and done.get((k["id"], g, r, kind)) == m:
                    continue
            main = (g, r, kind) == ("web", "WW", "W")   # 화면에서 제일 많이 보는 전세계 구글을 뷰티 전부 먼저, 그다음 뷰티의 나머지 자료
            if k["name"] in med:
                p = -18 if main else p - 13
            elif k["category"] == "뷰티":
                p = -15 if main else p - 8
            mo = "W" if kind == "W" else ""
            j = q("SELECT id, priority FROM jobs WHERE kind='trends' AND keyword_id=? AND gprop=? AND geo=? AND IFNULL(month,'')=? AND status IN ('queued','hold','running')",
                  (k["id"], g, r, mo))
            if not j:
                worker._add(k["id"], "trends", p, gprop=g, geo=r, **({"month": "W"} if mo else {}))
                n += 1
            elif j[0]["priority"] > p:
                x("UPDATE jobs SET priority=? WHERE id=?", (p, j[0]["id"]))
    x("COMMIT")
    if n:
        print("topics enqueue:", n, flush=True)
        w = q("SELECT MAX(next_at) t FROM jobs WHERE kind='trends' AND status='queued'")[0]["t"]   # 막혀 쉬는 중이거나 간격 중이면 새 줄도 같이 기다림
        if w and w > time.time():
            x("UPDATE jobs SET next_at=? WHERE kind='trends' AND status='queued' AND next_at<?", (min(w, time.time() + 6 * 3600), time.time()))


def _ask_ko(med):
    """한국어 화면의 후보도 한 번씩(영어 화면에 안 나오는 주제가 있음). 'rhode ← ko:rhode' 로 따로 적어 둠."""
    have = {r["name"] for r in q("SELECT name FROM topics WHERE name LIKE '% ← ko:%'")}
    ks = [k["name"] for k in q("SELECT name, category FROM keywords ORDER BY IFNULL(category,'')!='뷰티', id")]
    fail = 0
    for n in sorted(ks, key=lambda n: n not in med):
        key = f"{n} ← ko:{n}"
        if key in have or q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", ("ko_skip:" + n, time.time() - 86400)):
            continue
        try:
            c, fail = trends.suggest(n, "ko"), 0
        except trends.TrendsBlocked as e:   # 한 단어만 오류면 하루 뒤 다시, 셋이 이어지면 막힌 것이라 쉼
            fail += 1
            if fail >= 3:
                raise
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", ("ko_skip:" + n, str(e)[:100], time.time()))
            time.sleep(GAP * 3)
            continue
        x("INSERT OR REPLACE INTO topics VALUES(?,?,?)", (key, json.dumps(c, ensure_ascii=False), time.time()))
        time.sleep(GAP)


def _loop():
    last = 0.0
    bad = {}   # 이름 → 구글이 이 낱말에만 오류를 준 횟수
    while True:
        try:
            if time.time() - last > 900:
                last = time.time()
                enqueue()
            have = {r["name"] for r in q("SELECT name FROM topics")}
            med = _first()
            todo = q("SELECT k.id, k.name FROM keywords k LEFT JOIN krank r ON r.keyword_id=k.id ORDER BY IFNULL(k.category,'')!='뷰티', IFNULL(r.rank,9999), k.id")
            todo = sorted((k for k in todo if k["name"] not in have), key=lambda k: k["name"] not in med)
            try:   # 키워드 이름으로는 주제가 안 나오는 것(popmart → pop mart): 다르게 불러서 한 번 더
                alt = json.loads((ROOT / "seed" / "topic_ask.json").read_text("utf8"))
            except (OSError, ValueError):
                alt = {}
            c = _load(True)   # 고른 주제가 이상했으면 그 주제의 정식 이름(Lancôme 등)으로도 찾아봄: 같은 이름의 주제가 여럿일 때가 있음
            for n in {c["name"].get(b[0]) for b in c["bad"] if b[1:4] == ("web", "WW", "W")}:
                f = c["seed"].get(n)
                if f and f[1].lower() != n and f[1] not in alt.get(n, []):
                    alt.setdefault(n, []).append(f[1])
            for n, ts in alt.items():
                for t in ts:
                    if f"{n} ← {t}" not in have:
                        try:
                            c = trends.suggest(t)
                        except trends.TrendsBlocked:   # 어떤 단어(ebay 등)는 구글이 늘 오류를 줌 → 빈 것으로 두고 넘어감
                            c = []
                        x("INSERT OR REPLACE INTO topics VALUES(?,?,?)", (f"{n} ← {t}", json.dumps(c, ensure_ascii=False), time.time()))
                        time.sleep(GAP)
            _ask_ko(med)
            fail = skip = 0
            miss = []
            for k in todo:
                t = q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid LIMIT 1", (k["id"],))
                try:
                    c, fail = trends.suggest(t[0]["term"] if t else k["name"]), 0
                except trends.TrendsBlocked as e:   # 한 단어만 구글이 오류를 줄 때(steam 등)는 건너뛰고, 셋이 이어지면 쉼
                    fail, skip = fail + 1, 1
                    miss.append(k["name"])
                    print("topics:", k["name"], e, flush=True)
                    if fail >= 3:
                        raise
                    time.sleep(GAP * 3)
                    continue
                x("INSERT OR REPLACE INTO topics VALUES(?,?,?)", (k["name"], json.dumps(c, ensure_ascii=False), time.time()))
                time.sleep(GAP)
            for n in miss:   # 여기까지 왔으면 구글 전체가 막힌 게 아님. 같은 낱말만 세 번 오류면 주제 없음(검색어 그대로)으로 두고 그만 물어봄
                bad[n] = bad.get(n, 0) + 1
                if bad[n] >= 3:
                    x("INSERT OR REPLACE INTO topics VALUES(?,'[]',?)", (n, time.time()))
                    print("topics:", n, "구글이 늘 오류 → 검색어 그대로 씀", flush=True)
            time.sleep(900 if skip else 60)
        except Exception as e:
            print("topics:", type(e).__name__, e, flush=True)
            try:
                x("ROLLBACK")
            except Exception:
                pass
            time.sleep(900)


def start():
    threading.Thread(target=_loop, daemon=True, name="topics").start()


def cands(todo=False, names=()):
    seed = _load(True)["seed"]
    pick = lambda n: n.split(" ← ")[0] in names if names else (not todo or n not in seed)
    return {r["name"]: [[t["mid"], t["title"], t["type"]] for t in json.loads(r["cands"])][:5 if names else 3 if todo else 9]
            for r in q("SELECT name, cands FROM topics ORDER BY name") if pick(r["name"])}


def audit():
    """점검용: 고른 주제 말고 이름이 똑같은 다른 주제가 있는 키워드, 표기에 이름 자체가 없는(좁게 재는) 키워드."""
    c = _load(True)
    cs = {}
    for r in q("SELECT name, cands FROM topics"):
        cs.setdefault(r["name"].split(" ← ")[0], []).extend(json.loads(r["cands"] or "[]"))
    other, narrow_ = {}, {}
    for k in q("SELECT id, name FROM keywords ORDER BY name"):
        n = k["name"]
        sd = c["seed"].get(n)
        ok = {_norm(n)} | ({_norm(sd[1])} if sd else set())
        known = {c["mid"].get(n), sd[0] if sd else None} | set(sd[3] if sd and len(sd) > 3 else [])
        o = {t["mid"]: [t["title"], t["type"]] for t in cs.get(n, []) if _norm(t["title"]) in ok and t["mid"] not in known}
        if o:
            other[n] = [c["mid"].get(n), o]
        ts = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (k["id"],))]
        if n not in ts:
            narrow_[n] = ts
    return {"ko": q("SELECT COUNT(*) n FROM topics WHERE name LIKE '% ← ko:%'")[0]["n"], "다른 주제": other, "이름이 표기에 없음": narrow_}


RULE = "6"   # check 의 '0 구간' 기준을 고치면 올림: 옛 기준으로 버린 주제를 한 번 다시 봄


def forgive():
    """검사 기준을 고쳤을 때 옛 기준으로 버린 주제를 한 번 다시 봄. 이미 다른 주제로 바꾼 키워드는 그대로 둠."""
    if (q("SELECT value FROM meta WHERE key='topic_rule'") or [{"value": ""}])[0]["value"] != RULE:
        x("DELETE FROM topic_bad WHERE (why LIKE '%쯤부터 0' OR why LIKE '%거의 0' OR why LIKE '%좁은 주제') AND NOT EXISTS "
          "(SELECT 1 FROM gbasis b WHERE b.keyword_id=topic_bad.keyword_id AND b.gprop=topic_bad.gprop AND b.geo=topic_bad.geo AND b.kind=topic_bad.kind)")
        vs = ",".join("?" * len(VAGUE))   # 견줄 검색어가 못 미더운 이름은 더 느슨한 기준으로 다시
        x(f"DELETE FROM topic_bad WHERE keyword_id IN (SELECT id FROM keywords WHERE name IN ({vs}))", tuple(VAGUE))
        x("INSERT OR REPLACE INTO meta VALUES('topic_rule',?,?)", (RULE, time.time()))
        _load(True)


def raw(n, geo="WW"):
    """점검용: 크기 비교 요청에서 받은 이 키워드의 주제·검색어 값을 분기 평균으로. 같은 줄 = 같은 요청이라 그대로 견줄 수 있음."""
    from .joint import T
    out = []
    for r in q("SELECT at, data FROM joint_req WHERE geo=? ORDER BY id", (geo,)):
        d = json.loads(r["data"])
        row = {}
        for k in (n, n + T):
            s = d["series"].get(k)
            if not s:
                continue
            by = {}
            for w, v in s.items():
                by.setdefault(f"{w[2:4]}.{(int(w[5:7]) + 2) // 3}Q", []).append(v)
            row[(d.get("terms") or {}).get(k, [""])[0]] = " ".join(f"{sum(v) / len(v):.1f}" for _, v in sorted(by.items()))
        if row:
            out.append(row)
    return out


def state():
    """점검용: 주제로 바뀐 것·검색어로 남은 것."""
    c = _load(True)
    ks = q("SELECT id, name, category FROM keywords ORDER BY name")
    ser = [(g, r, "W") for g, r, _ in WEEKLY] + [(g, r, "M") for g, r, _ in MONTHLY]
    done = {(r["keyword_id"], r["gprop"], r["geo"], r["kind"]) for r in q("SELECT * FROM gbasis")}
    out = {}
    for name, sel in (("뷰티", [k for k in ks if k["category"] == "뷰티"]), ("나머지", [k for k in ks if k["category"] != "뷰티"])):
        t = [k for k in sel if c["mid"].get(k["name"])]
        out[name] = {"키워드": len(sel), "주제 있음": len(t), "검색어로 둠": [k["name"] for k in sel if not c["mid"].get(k["name"])],
                     "바뀜": {f"{g}:{r}:{kd}": sum((k["id"], g, r, kd) in done for k in t) for g, r, kd in ser},
                     "아직(전세계 구글)": [k["name"] for k in t if (k["id"], "web", "WW", "W") not in done]}
    out["이상해서 검색어로"] = [[c["name"].get(r["keyword_id"]), r["gprop"], r["geo"], r["kind"], r["why"]] for r in q("SELECT * FROM topic_bad ORDER BY at")]
    return out
