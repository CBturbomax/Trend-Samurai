"""'크기 비교': 여러 키워드를 같은 기준(보이는 것 중 최고=100)으로 겹쳐 봄.

구글은 요청마다 그 안의 최고를 100으로 맞춰서, 따로 받은 키워드끼리는 높이 비교가 안 됨. 같은 요청에 든 키워드끼리만 비율을 앎.
그래서(12/22 고침, 예전엔 묶음마다 따로 저장해 조합이 바뀌면 전부 다시 물었음):

1) 구글에 물은 원자료를 joint_req 표에 한 번만 저장하고 지우지 않음(예전 묶음 결과도 그대로 옮겨 씀).
2) 같은 요청에 든 키워드끼리 비율로 잇고(A-B, B-C 를 알면 A-C 도 앎), 가장 정확한 길로 모두 같은 기준에 맞춤.
   → 한 번 이어진 키워드는 어떤 조합이든 바로 그림. 새로 묻는 건 아직 안 이어진 키워드뿐.
3) 모양(주간 선)은 매주 따로 받는 흐름 값(trends_w)을 쓰고 joint_req 에서는 '크기'만 가져옴 → 새 주가 붙어도 다시 묻지 않음.
4) 크기가 아주 다르면 작은 쪽이 0~1로 뭉개지므로, 크기가 비슷한 '다리' 키워드를 골라 같이 물음.
5) 매주 흐름 값을 크기가 비슷한 키워드끼리 다섯 개씩 묶어 받으므로(companions) 받을 때마다 저절로 이어짐.
6) 기준은 구글 '주제'(topics.py). 같은 키워드라도 주제로 잰 것(이름 뒤 T)과 검색어로 잰 것은 다른 칸으로 두고,
   화면엔 주제 값이 있으면 주제, 아직 없거나 맞는 주제가 없으면 검색어 값을 줌(term 에 표시).
geo 자리에는 "WW"·"US"(구글 검색) 말고도 "youtube:WW"·"froogle:WW" 같은 것이 옴(묶어 받을 때 크기를 알려고).

구글이 이 서버를 자주 막아서: 막혀 쉬는 중이면 묻지 않고, 직전 요청과 90초는 띄우고, 실패하면 30분 쉼. 요청 뒤엔 일반 수집 줄도 간격만큼 미룸.
"""
import datetime as dt
import heapq
import json
import statistics
import sys
import threading
import time

from . import autotune, topics
from .db import q, x
from .sources import trends

FAIL_WAIT = 1800
GEOS = ("WW", "US")
SPIKE = ("2026-03-15", "2026-07-05")   # 상관없는 키워드 수십 개가 같이 튄 구간 → 크기 계산에서 뺌
T = "\t"           # 이름 뒤에 붙으면 주제로 잰 것
KEEP = 500         # 이어 붙일 때 볼 최근 요청 수
ROUGH = 0.7        # 오차 점수가 이보다 크면 '대충' — 다음 주간 수집 때 알맞은 다리로 다시 잼
_LOCK = threading.Lock()   # 구글에 한 번에 하나씩만 물음
_GL = threading.Lock()
_BL = threading.Lock()
_G = {}            # geo → 이어 붙인 결과
_WANT = {}         # geo → 이어야 할 [(키워드들, 같이 보는 키워드들)]
_RUN = set()


def init():
    x("CREATE TABLE IF NOT EXISTS joint_req(id INTEGER PRIMARY KEY, geo TEXT, at REAL, src TEXT UNIQUE, data TEXT)")
    for r in q("SELECT key, value, updated_at FROM meta WHERE key LIKE 'joint:web:%' AND key NOT LIKE '%:fail'"):   # 예전 묶음 결과(meta 에도 그대로 남김)
        try:
            o = json.loads(r["value"])
        except ValueError:
            continue
        if o.get("composed") or not o.get("series"):   # 다른 묶음을 이어 만든 것 = 원자료 아님
            continue
        geo = o.get("geo") or ("US" if r["key"].startswith("joint:web:US:") else "WW")
        x("INSERT OR IGNORE INTO joint_req(geo,at,src,data) VALUES(?,?,?,?)",
          (geo, r["updated_at"], "old:" + r["key"], json.dumps({"series": o["series"], "terms": o.get("terms")}, ensure_ascii=False)))


def _nm(node):
    return node.rstrip(T)


def _src(geo):
    g, _, r = geo.rpartition(":")
    return g or "web", r


def _terms(name):
    if name.endswith(T):
        return [topics.mid(_nm(name))]
    if topics.gterms(name):
        return topics.gterms(name)[:5]
    ts = [r["term"] for r in q("SELECT v.term FROM variants v JOIN keywords k ON k.id=v.keyword_id WHERE k.name=? ORDER BY v.rowid", (name,))]
    return ts or [name]


def _save(geo, src, series, terms):
    key = lambda n: n if _nm(n) in series and _nm(n) + T in series else _nm(n)   # 주제와 검색어를 같이 물었으면 따로 적음
    series, terms = {key(n): v for n, v in series.items()}, {key(n): v for n, v in terms.items()}
    x("INSERT OR REPLACE INTO joint_req(geo,at,src,data) VALUES(?,?,?,?)",
      (geo, time.time(), src, json.dumps({"series": series, "terms": terms}, ensure_ascii=False)))
    g = graph(geo, True)
    if geo in GEOS:
        fill = {_node(n, terms): s for n, s in series.items()}
        fill_missing({"geo": geo, "series": {n: s for n, s in fill.items() if (g["raw"].get((g["last"], n)) or (0, 0))[1] >= 3}})


def _node(n, terms):
    t = (terms or {}).get(n)
    return n if n.endswith(T) else n + T if t and str(t[0]).startswith("/") else n


# ── 이어 붙이기 ──────────────────────────────────────────
def _fit(raw, shape, need=52):
    """요청 속 값(raw) = 모양(shape) × m. → (m, 평균 raw 값, 어긋난 정도)"""
    ws = [w for w in raw if w in shape and not SPIKE[0] <= w <= SPIKE[1]]
    if len(ws) < need:
        return None
    a, b, c = sum(raw[w] for w in ws), sum(shape[w] for w in ws), sum(raw[w] * shape[w] for w in ws)
    if c <= 0:
        return None
    m = c / sum(shape[w] ** 2 for w in ws)   # 큰 주일수록 무겁게: 작은 주는 구글이 0·1로 반올림해 단순 합이면 작은 키워드가 더 작게 나옴
    return m, c / b, sum(abs(raw[w] - shape[w] * m) for w in ws) / a


def _build(geo):
    gp, gg = _src(geo)
    live = {r["name"]: r["mid"] for r in q("SELECT k.name, b.mid FROM gbasis b JOIN keywords k ON k.id=b.keyword_id WHERE b.gprop=? AND b.geo=? AND b.kind='W'", (gp, gg))}
    reqs, fresh = [], set()
    rows = q("SELECT * FROM (SELECT * FROM joint_req WHERE geo=? ORDER BY id DESC LIMIT ?) UNION SELECT * FROM joint_req WHERE geo=? AND src LIKE 'old:%' ORDER BY id", (geo, KEEP, geo))
    for r in rows:
        d = json.loads(r["data"])
        fresh |= {n for n in d["series"] if topics.gterms(n) and list((d.get("terms") or {}).get(n) or []) == topics.gterms(n)}
    for r in rows:
        d = json.loads(r["data"])
        ser = {}
        for n, s in d["series"].items():
            c = _node(n, d.get("terms"))
            if not c.endswith(T) and c in fresh and list((d.get("terms") or {}).get(n) or []) != topics.gterms(c):   # 새로 정한 구글 검색어 값이 들어왔으면 옛 검색어 값은 안 봄(들어오기 전엔 옛 값을 계속 보여 줌: 화면에서 사라지지 않게)
                continue
            if not c.endswith(T) or d["terms"][n][0] == (live.get(_nm(n)) or topics.mid(_nm(n))):   # 주제를 다른 것으로 바꿨으면 옛 주제 값은 안 봄
                ser[c] = s
        reqs.append((r["id"], r["at"], r["src"], {"series": ser}))
    names = {n for _, _, _, d in reqs for n in d["series"]}
    kids = {r["name"]: r["id"] for r in q("SELECT id, name FROM keywords")}
    shape, at, since, term = {}, {}, {}, {}
    big = lambda n: max((d["series"][n] for _, _, _, d in reqs if n in d["series"]), key=lambda s: sum(s.values()) / max(1, len(s)))   # 요청 원자료 중 가장 또렷한 것
    for n in names:   # 구글이 늦게 만든 주제: 생기기 전 0은 크기를 잴 때 빼고, 모양은 검색어 값으로 이음
        if n.endswith(T) and _nm(n) in kids and _nm(n) not in topics.VAGUE:
            o = {r["week"]: r["value"] for r in q(f"SELECT week, value FROM {'trends_w_term' if _nm(n) in live else 'trends_w'} WHERE keyword_id=? AND gprop=? AND geo=? AND partial=0", (kids[_nm(n)], gp, gg))}
            a = topics.late(big(n), o)
            if a:
                since[n], term[n] = a[0], o
    for *_, d in reqs:
        for n in since.keys() & d["series"].keys():
            d["series"][n] = {w: v for w, v in d["series"][n].items() if w >= since[n]}
    for n in names:
        if _nm(n) not in kids:
            continue
        own = {}
        if n.endswith(T) == (_nm(n) in live) or not n.endswith(T):   # 지금 기준이면 화면 값, 예전 검색어면 따로 남겨 둔 값
            tb = "trends_w" if n.endswith(T) == (_nm(n) in live) else "trends_w_term"
            rs = q(f"SELECT week, value, updated_at FROM {tb} WHERE keyword_id=? AND gprop=? AND geo=? AND partial=0", (kids[_nm(n)], gp, gg))
            own = {r["week"]: r["value"] for r in rs}
        if len(own) >= 60 and sum(1 for v in own.values() if v) >= 20:
            shape[n], at[n] = own, max(r["updated_at"] for r in rs)[:10]
            if at[n] < "2001":   # 크기 비교 값으로 채워 둔 것(fill_missing)
                at[n] = dt.date.fromtimestamp(max(t for _, t, _, d in reqs if n in d["series"])).isoformat()
        else:   # 아직 흐름 값이 없으면 요청 원자료 중 가장 또렷한 것을 모양으로
            best = _whole(big(n), n, since, term)
            if sum(best.values()) > 0:
                shape[n] = best
                at[n] = dt.date.fromtimestamp(max(t for _, t, _, d in reqs if n in d["series"])).isoformat()
    for n in list(shape):   # 흐름 값이 같이 받은 값들과 전부 딴판이면(엉터리 표본) 같이 받은 값을 모양으로
        fs = [f for f in (_fit(d["series"][n], shape[n], 20 if n in since else 52) for _, _, _, d in reqs if n in d["series"]) if f and f[1] >= 3]
        if fs and min(f[2] for f in fs) > 0.5:
            _, t, best = max(((sum(d["series"][n].values()), t, d["series"][n]) for _, t, _, d in reqs if n in d["series"]), key=lambda v: v[0])
            shape[n], at[n] = _whole(best, n, since, term), dt.date.fromtimestamp(t).isoformat()
    raw, adj, bad, pair = {}, {n: [] for n in shape}, [], {}
    for rid, _, src, d in reqs:
        pts = []
        for n in [n for n in d["series"] if not n.endswith(T) and n + T in d["series"]]:   # 주제와 검색어를 한 요청에서 같이 물은 것: 둘 다 재던 주만 견줌
            a, b = d["series"][n + T], d["series"][n]
            ws = [w for w in a if w in b and not SPIKE[0] <= w <= SPIKE[1]]
            pair.setdefault(n, []).append((sum(a[w] for w in ws) / max(1, len(ws)), sum(b[w] for w in ws) / max(1, len(ws))))
        for n, s in d["series"].items():
            f = _fit(s, shape[n], 20 if n in since else 52) if n in shape else None
            if not f:
                continue
            raw[(rid, n)] = f
            if f[1] < 0.15 or (f[1] >= 3 and f[2] > 0.5):   # 거의 0 = 못 잼 · 모양이 딴판 = 엉터리 표본
                if f[1] >= 0.15:
                    bad.append([src, n, round(f[2], 2)])
                continue
            pts.append((n, f[0], 1 / min(f[1], 25) + 0.3 * f[2]))   # 또렷하고 모양이 맞는 요청일수록 믿음
        for a, ma, ca in pts:
            for b, mb, cb in pts:
                if a != b:
                    adj[a].append((b, mb / ma, ca + cb + 0.02))
    comp = {}
    for n in shape:
        if n not in comp:
            st = [n]
            while st:
                c = st.pop()
                if c not in comp:
                    comp[c] = n
                    st += [b for b, _, _ in adj[c]]
    size = {}
    for c in comp.values():
        size[c] = size.get(c, 0) + 1
    same = {}   # 날짜·값이 키워드마다 똑같이 되풀이되므로 하나만 두고 같이 가리킴(메모리만 줄고 내용은 같음)
    shape = {n: {sys.intern(w): same.setdefault((type(v), v), v) for w, v in s.items()} for n, s in shape.items()}
    g = {"t": time.time(), "shape": shape, "at": at, "raw": raw, "adj": adj, "comp": comp, "pair": pair, "since": since, "bad": bad, "last": reqs[-1][0] if reqs else 0, "n": len(reqs), "jp": gg == "JP",
         "main": max(size, key=size.get) if size else None, "size": size}
    g["scale"], g["cost"] = _walk(g, _hub(g)) if g["main"] else ({}, {})
    return g


def _whole(s, n, since, term):
    """늦게 생긴 주제(since 뒤만 남긴 값)의 앞을 검색어 값 × 비율로 채운 모양."""
    if n not in since:
        return s
    ws = [w for w in s if w in term[n] and not SPIKE[0] <= w <= SPIKE[1]]
    b = sum(term[n][w] for w in ws)
    r = sum(s[w] for w in ws) / b if b else 0
    return {**{w: round(v * r, 2) for w, v in term[n].items() if w < since[n]}, **s}


def graph(geo, new=False):
    """이어 붙인 결과. 15분 지나면 있는 것을 바로 주고 뒤에서 새로 만듦."""
    g = _G.get(geo)
    if g and not new:
        if time.time() - g["t"] > 900:
            g["t"] = time.time()
            threading.Thread(target=graph, args=(geo, True), daemon=True).start()
        return g
    with _BL:
        if new or geo not in _G:
            _G[geo] = _build(geo)
        return _G[geo]


def _hub(g):
    """가장 큰 덩어리에서 가장 많이, 또렷하게 이어진 키워드."""
    ns = [n for n, c in g["comp"].items() if c == g["main"]]
    return max(ns, key=lambda n: (sum(1 / c for _, _, c in g["adj"][n]), n))


def _walk(g, root):
    """root 를 1로 두고 오차 점수가 가장 작은 길로 모두의 크기를 구함."""
    scale, cost, heap = {}, {}, [(0.0, root, 1.0)]
    while heap:
        c, n, s = heapq.heappop(heap)
        if n in scale:
            continue
        scale[n], cost[n] = s, c
        for b, r, e in g["adj"][n]:
            if b not in scale:
                heapq.heappush(heap, (c + e, b, s * r))
    return scale, cost


def _peak(g, n):
    v = [y for w, y in g["shape"][n].items() if not SPIKE[0] <= w <= SPIKE[1]]
    return max(v or [0]) * g["scale"].get(n, 0)


# ── 화면에 주기 ──────────────────────────────────────────
def get(names, geo="WW", ask=True, basis=""):
    """저장된 값으로 바로. 아직 안 이어진 키워드가 있으면 있는 것부터 주고(missing) 뒤에서 그것만 받음."""
    names = list(dict.fromkeys(names))
    g = graph(geo)
    kids = {r["name"]: r["id"] for r in q("SELECT id, name FROM keywords")}
    want = {n: bool(basis != "term" and n in kids and topics.use(kids[n], "web", geo)) for n in names}
    good = {n: want[n] and (basis == "topic" or fine(g, n)) for n in names}   # 검사를 통과한 주제만 화면에(아니면 검색어)
    opts = {n: [c for c in ((n + T, n) if good[n] else (n,)) if c in g["comp"]] for n in names}
    cnt = {}
    for n in names:
        for c in {g["comp"][o] for o in opts[n]}:
            cnt[c] = cnt.get(c, 0) + 1
    best = max(cnt, key=lambda c: (cnt[c], c == g["main"])) if cnt else None
    show = {n: next(o for o in opts[n] if g["comp"][o] == best) for n in names if any(g["comp"][o] == best for o in opts[n])}
    have = list(show)
    out = {"geo": geo, "series": {}}
    if have:
        scale, cost = _walk(g, show[have[0]])
        ser = {n: {w: v * scale[show[n]] for w, v in g["shape"][show[n]].items()} for n in have}
        mx = max((v for s in ser.values() for v in s.values()), default=0) or 1
        out["series"] = {n: {w: round(v / mx * 100, 2) for w, v in sorted(ser[n].items())} for n in have}
        out["at"] = min(g["at"][show[n]] for n in have)
        out["rough"] = [n for n in have if g["cost"].get(show[n], cost[show[n]]) > ROUGH]
        old = [n for n in have if not show[n].endswith(T)]
        out["term"] = old if len(old) < len(have) else []   # 주제와 섞였을 때 검색어로 센 키워드
        if ask:   # 지금 보고 있는데 아직 검색어 값이면 주제 받는 차례를 맨 앞으로(요청이 늘지는 않음)
            for n in old:
                if want[n]:
                    x("UPDATE jobs SET priority=-19 WHERE kind='trends' AND keyword_id=? AND gprop='web' AND geo=? AND month='W' AND status='queued' AND priority>-19", (kids[n], geo))
    miss = [n for n in names if n not in have]
    if miss:
        nd = {n: n + T if want[n] and (good[n] or n + T not in g["shape"]) else n for n in miss}
        lone = have and best != g["main"] and _tried(geo, show[have[0]]) >= 2   # 같이 보는 쪽을 큰 덩어리에 못 이음
        none = miss if lone else [n for n in miss if _tried(geo, nd[n]) >= 2]
        need = [n for n in miss if n not in none]
        out["none"] = none
        if need:
            out.update(missing=need, pending=True)
            wait = _wait_until(geo)
            if wait > time.time():
                out["blocked"] = int(wait)
            elif ask:
                _start(geo, [nd[n] for n in need], [show[n] for n in have])
    return out


def _tried(geo, name):
    """최근 7일에 재 봤는데도 못 이은 횟수(검색량이 너무 적은 키워드에 구글 요청을 계속 쓰지 않게)."""
    r = q("SELECT value FROM meta WHERE key=? AND updated_at>?", (f"joint_try:{geo}:{name}", time.time() - 7 * 86400))
    return int(r[0]["value"]) if r else 0


def _wait_until(geo):
    """구글이 막아 쉬는 중이면 그 끝 시각(worker._trends_pause 와 같은 계산)."""
    until = 0.0
    r = q("SELECT value, updated_at FROM meta WHERE key='trends_blocks'")
    if r and r[0]["value"] not in ("0", ""):
        until = r[0]["updated_at"] + min(2400 * 2 ** (int(r[0]["value"]) - 1), 6 * 3600)
    f = q("SELECT updated_at FROM meta WHERE key='joint_fail'")
    return max(until, f[0]["updated_at"] + FAIL_WAIT if f else 0.0)


# ── 구글에 묻기 ──────────────────────────────────────────
def _start(geo, need, near):
    with _GL:
        w = _WANT.setdefault(geo, [])
        if all(any(n in a for a, _ in w) for n in need):
            return
        w.append((need, near))
        if geo in _RUN:
            return
        _RUN.add(geo)
    threading.Thread(target=_work, args=(geo,), daemon=True, name=f"joint-{geo}").start()


def _work(geo):
    try:
        while True:
            with _GL:
                if not _WANT.get(geo):
                    _RUN.discard(geo)
                    return
                need, near = _WANT[geo][0]
            _measure(geo, need, near)
            with _GL:
                _WANT[geo].pop(0)
    except Exception as e:
        print("joint:", geo, type(e).__name__, e, flush=True)
        x("INSERT OR REPLACE INTO meta VALUES('joint_fail',?,?)", (f"{type(e).__name__}: {e}"[:200], time.time()))
        with _GL:
            _WANT.pop(geo, None)
            _RUN.discard(geo)


def _bridges(g, avoid=()):
    """다리로 쓸 키워드 [(최고 크기, 이름, 검색어)]: 표기가 하나고, 크기를 또렷이 알고, 들쭉날쭉하지 않은 것."""
    out = []
    for n, c in g["cost"].items():
        if _nm(n) in avoid or c > 0.6 or g["jp"] and not n.endswith(T):
            continue
        ts = _terms(n)
        if not ts[0]:
            continue
        v = [y for w, y in g["shape"][n].items() if not SPIKE[0] <= w <= SPIKE[1]]
        if len(ts) == 1 and v and statistics.median(v) >= 0.2 * max(v):
            out.append((_peak(g, n), n, ts[0]))
    return sorted(out)


def _pick(g, near, target=None, avoid=()):
    """target(원하는 최고 크기)에 가장 가까운 다리. 모르면 같이 보는 키워드들의 중간 크기."""
    bs = _bridges(g, avoid)
    if not bs:
        return None
    if target is None:
        ps = sorted(_peak(g, n) for n in near if n in g["scale"]) or [b[0] for b in bs]
        target = ps[len(ps) // 2]
    return min(bs, key=lambda b: abs(_log(b[0]) - _log(target)))


def _log(v):
    import math
    return math.log(max(v, 1e-9))


def _measure(geo, need, near):
    """need 를 큰 덩어리에 이음. 한 요청에 다리 1개 + 표기 4개까지."""
    target, avoid = {}, set()
    for turn in range(2):
        g = graph(geo)
        main = {n for n, c in g["comp"].items() if c == g["main"]}
        todo = [n for n in need if n not in main]
        if near and not any(n in main for n in near):   # 같이 보는 것들도 큰 덩어리와 떨어져 있으면 하나를 같이 이음
            todo = [near[0]] + [n for n in todo if n not in near]
        if not todo:
            return
        groups, cur, used = [], [], 0
        for n in todo:
            k = len(_terms(n))
            if turn or cur and used + k > 4:   # 두 번째는 크기에 맞는 다리로 하나씩
                groups.append(cur)
                cur, used = [], 0
            cur.append(n)
            used += k
        groups = [c for c in groups + [cur] if c]
        for grp in groups:
            g = graph(geo)
            br = _pick(g, near, target.get(grp[0]), avoid | {_nm(n) for n in grp}) if g["main"] else None
            _request(geo, grp, br)
            g = graph(geo)
            rb = (g["raw"].get((g["last"], br[1])) or (0, 0))[1] if br else 0
            for n in grp:
                if n in g["comp"] and g["comp"][n] == g["main"]:
                    continue
                x("INSERT INTO meta VALUES(?,'1',?) ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1, updated_at=excluded.updated_at",
                  (f"joint_try:{geo}:{n}", time.time()))
                if br:   # 다리가 뭉개졌으면 훨씬 큰 다리로, 키워드가 뭉개졌으면 훨씬 작은 다리로
                    target[n] = br[0] * (30 if rb < 0.5 else 1 / 30)


def _request(geo, grp, br):
    """grp 키워드들을 다리와 같이 물어 joint_req 에 저장. 표기가 많으면 나눠 묻고 기준 검색어로 이어 붙임."""
    terms = {n: _terms(n) for n in grp}
    flat = [(n, t) for n in grp for t in terms[n]]
    anchor = br[2] if br else flat[0][1]
    rest = [t for _, t in flat if t != anchor]
    vals, ref = {}, None
    for i in range(0, max(1, len(rest)), 4):
        ch = rest[i:i + 4]
        done = _ask([anchor] + ch, geo)
        a, f = done.get(anchor, {}), 1.0
        if ref is None:
            ref = vals[anchor] = a
        else:
            ws = [w for w in ref if w in a]
            sa = sum(a[w] for w in ws)
            if not sa:
                continue
            f = sum(ref[w] for w in ws) / sa
        for t in ch:
            vals[t] = {w: v * f for w, v in done.get(t, {}).items()}
    weeks = sorted(set().union(*vals.values())) if vals else []
    series = {n: {w: round(sum(vals.get(t, {}).get(w, 0) for t in terms[n]), 2) for w in weeks} for n in grp}
    if br:
        series[br[1]] = {w: ref.get(w, 0) for w in weeks}
        terms[br[1]] = [br[2]]
    _save(geo, f"ask:{time.time():.0f}:{'|'.join(_nm(n) for n in grp)}", series, terms)


def _zeros(vals):
    vals = vals[-104:]
    return sum(1 for v in vals if not v) / len(vals) if vals else 1.0


def garbage(done):
    """구글이 막기 직전에 주는 '대부분 0' 엉터리 표본인가(모든 검색어가 최근 2년의 절반 넘게 0)."""
    return not done or min(_zeros([s[w] for w in sorted(s)]) for s in done.values()) >= 0.5


def _ask(terms, geo):
    with _LOCK:
        if _wait_until(geo) > time.time():
            raise trends.TrendsBlocked("구글이 막아 쉬는 중")
        last = max([t for t, _ in autotune.STATS["trends"]] or [0])
        if time.time() - last < 90:
            time.sleep(90 - (time.time() - last))
        try:
            data = trends.fetch_weekly(terms, "", "" if geo == "WW" else geo)
        except trends.TrendsBlocked:
            autotune.record("trends", False)
            raise
        autotune.record("trends", True)
        try:   # 일반 수집 줄이 바로 이어서 묻지 않게
            from .worker import _trends_gap
            _trends_gap()
        except Exception:
            pass
    done = {t: {w: v for w, v, p in rows if not p} for t, rows in data.items()}
    if garbage(done):
        raise trends.TrendsBlocked("엉터리 표본(대부분 0)")
    return done


# ── 매주 흐름 값을 받을 때 다리 얹기(추가 요청 없음) ─────────────
def bridge_for(kid, geo, terms):
    """이 키워드의 주간 요청에 같이 넣을 다리 (이름, 검색어). 이미 또렷이 이어졌거나 자리가 없으면 None.
    다리가 키워드보다 작아야 키워드 값(최고=100)이 그대로라서 작은 것을 고름."""
    if len(terms) > 4 or geo not in GEOS or q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", (f"joint_skip:{geo}:{kid}", time.time() - 14 * 86400)):
        return None
    g = graph(geo)
    if not g["main"]:
        return None
    name = q("SELECT name FROM keywords WHERE id=?", (kid,))[0]["name"]
    bs = [b for b in _bridges(g, {name}) if b[2] not in terms]
    if not bs:
        return None
    if name in g["scale"]:
        if g["cost"][name] <= ROUGH:
            return None
        b = _pick(g, (), _peak(g, name) * 0.35, {name})
        if not b or b[0] > _peak(g, name) * 0.8:
            return None
    else:
        b = bs[len(bs) // 5]
    return (b[1], b[2]) if b[2] not in terms else None


def save_weekly(kid, geo, terms, data, br):
    """얹은 다리와 함께 받은 주간 값 저장. → 키워드 값이 다리에 안 눌렸으면(최고 100) True."""
    done = {t: {w: v for w, v, p in rows if not p} for t, rows in data.items()}
    b = done.pop(br[1], {})
    if garbage({**done, br[1]: b}):
        return True   # 엉터리 표본인지는 원래 수집 규칙이 판단
    name = q("SELECT name FROM keywords WHERE id=?", (kid,))[0]["name"]
    weeks = sorted(set().union(b, *done.values()))
    series = {name: {w: sum(s.get(w, 0) for s in done.values()) for w in weeks}, br[0]: {w: b.get(w, 0) for w in weeks}}
    _save(geo, f"week:{geo}:{kid}:{dt.date.today().isoformat()}", series, {name: terms, br[0]: [br[1]]})
    if max((v for rows in (data[t] for t in terms if t in data) for _, v, _ in rows), default=0) >= 100:
        return True
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"joint_skip:{geo}:{kid}", br[0], time.time()))
    return False


# ── 비슷한 크기끼리 묶어 받기 ──────────────────────────────
def companions(geo, node, pool, tries=0):
    """node 와 한 요청에 같이 물을 [이름들](pool 에서, 4개까지)과 다리. 크기를 알면 비슷한 것끼리(값이 눌리지 않게),
    모르면 모르는 것 셋 + 크기를 아는 다리 하나로 먼저 크기를 잼. 이미 한 번 눌렸으면(tries) 혼자 물어 반드시 또렷하게."""
    g = graph(geo)

    def pk(n):
        return _peak(g, n) if g["cost"].get(n, 9) <= 1.2 else 0
    p = pk(node)
    if p:
        if tries >= 2:
            return [], None
        out, lo, hi = [], p, p
        for n in sorted((n for n in pool if pk(n) and _nm(n) != _nm(node)), key=lambda n: abs(_log(pk(n)) - _log(p))):
            if max(hi, pk(n)) / min(lo, pk(n)) <= 2:
                out.append(n)
                lo, hi = min(lo, pk(n)), max(hi, pk(n))
            if len(out) == 4:
                break
        return out, None
    bs = _bridges(g, {_nm(node)}) if g["main"] else []
    if tries:   # 다른 것에 눌려 크기를 못 쟀음 = 아주 작음 → 작은 다리와 둘이서
        return [], (bs[0][1], bs[0][2]) if bs and tries < 2 else None
    w = graph("WW")

    def guess(n):   # 구글 검색 크기를 아는 것끼리는 유튜브·쇼핑에서도 비슷하겠거니
        return next((_peak(w, c) for c in (n, _nm(n), _nm(n) + T) if c in w["scale"]), 0)
    un, seen = [], {_nm(node)}
    a = guess(node)
    for n in sorted((n for n in pool if not pk(n)), key=lambda n: abs(_log(guess(n)) - _log(a)) if a and guess(n) else 50):
        if _nm(n) not in seen:
            seen.add(_nm(n))
            un.append(n)
    un = un[:3 if bs else 4]
    bs = [b for b in bs if b[1] not in un and _nm(b[1]) not in {_nm(n) for n in un}]
    if not bs:
        return un, None
    b = min(bs, key=lambda b: abs(_log(b[0]) - _log(a))) if a and geo == "WW" else bs[len(bs) // 2]
    return un, (b[1], b[2])


def fine(g, name):
    """받은 주제 값이 멀쩡한가(검색어와 견줘 끊김·뜀·좁음이 없나). 한 번 본 결과는 g 에 적어 둠."""
    ok = g.setdefault("ok", {})
    if name not in ok:
        s = g["shape"].get(name + T)
        ok[name] = "아직" if not s else topics.check(s, {} if name in topics.VAGUE else g["shape"].get(name) or {}) or topics.narrow(name, _ratio(g, name))
    return not ok[name]


def ratio(geo, name):
    return _ratio(graph(geo), name)


def _ratio(g, name):
    """주제로 잰 크기 ÷ 검색어로 잰 크기(둘 다 또렷이 알 때만)."""
    a, b = name + T, name
    both = g["pair"].get(name)
    if both and max(max(p) for p in both) >= 5:   # 한 요청에서 같이 물었으면 그대로 견줌
        va, vb = max(both, key=max)
        return va / max(vb, 0.1)
    if g["cost"].get(a, 9) > 0.8 or g["cost"].get(b, 9) > 0.8:
        return None
    ws = [w for w in g["shape"][a] if w in g["shape"][b] and w >= g["since"].get(a, "") and not SPIKE[0] <= w <= SPIKE[1]][-104:]
    y = sum(g["shape"][b][w] for w in ws) * g["scale"][b]
    return sum(g["shape"][a][w] for w in ws) * g["scale"][a] / y if y else None


def save_batch(geo, series, terms):
    _save(geo, f"batch:{geo}:{time.time():.0f}:{'|'.join(_nm(n) for n in series)}", series, terms)


# ── 흐름 값이 아직 없는 키워드 먼저 채우기 ─────────────────────
def fill_missing(out):
    """아직 구글 줄을 기다리는 키워드의 '흐름 비교' 주간 선을, 크기 비교로 이미 받아 둔 값으로 먼저 채움.

    같은 구글 주간 값이라 자기 최고를 100으로 다시 맞추면 흐름은 같음. updated_at 을 옛날로 적어
    원래 수집은 그대로 진행되고, 받으면 통째로 바뀜. 이미 받은 자료는 건드리지 않음."""
    for n, s in (out.get("series") or {}).items():
        kid = q("SELECT id FROM keywords WHERE name=?", (_nm(n),))
        if n.endswith(T) and n in graph(out["geo"])["since"]:   # 늦게 생긴 주제는 앞을 이어 붙인 모양으로
            s = graph(out["geo"])["shape"].get(n) or s
        mx = max(s.values(), default=0)
        if not kid or mx <= 0:
            continue
        kid = kid[0]["id"]
        if q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop='web' AND geo=? LIMIT 1", (kid, out["geo"])):
            continue
        if n.endswith(T) and not (topics.use(kid, "web", out["geo"]) and fine(graph(out["geo"]), _nm(n))):
            continue
        if n.endswith(T):
            x("INSERT OR REPLACE INTO gbasis VALUES(?,'web',?,'W',?,0)", (kid, out["geo"], topics.mid(_nm(n))))
        for w, v in s.items():
            x("INSERT OR IGNORE INTO trends_w VALUES(?,?,?,?,?,?,?)",
              (kid, "web", out["geo"], w, round(v / mx * 100, 1), 0, "2000-01-01T00:00:00+00:00"))
        print("joint fill:", _nm(n), out["geo"], len(s), flush=True)


def fill_all():
    """서버 시작 때: 저장돼 있는 크기 비교 값으로 빈 키워드를 채움."""
    for geo in GEOS:
        g = graph(geo)
        for n, s in sorted(g["shape"].items(), key=lambda kv: not kv[0].endswith(T)):
            if max((r[1] for (_, m), r in g["raw"].items() if m == n), default=0) >= 1:
                fill_missing({"geo": geo, "series": {n: s}})


def state(geo):
    """점검용: 이어진 키워드 수, 못 믿어 뺀 값, 예전 묶음 결과와 지금 값 비교."""
    g = graph(geo)
    out = {"requests": g["n"], "linked": sum(1 for c in g["comp"].values() if c == g["main"]), "groups": sorted(g["size"].values(), reverse=True),
           "keywords": q("SELECT COUNT(*) n FROM keywords")[0]["n"], "running": sorted(_RUN), "want": [a for a, _ in _WANT.get(geo, [])],
           "wait": max(0, int(_wait_until(geo) - time.time())), "bad": g["bad"],
           "late": {_nm(n): w for n, w in g["since"].items()}, "ratio": {n: round(r, 2) for n in sorted(g["shape"]) if not n.endswith(T) and n + T in g["shape"] for r in [_ratio(g, n)] if r},
           "topic_no": {n[:-1]: g["ok"][n[:-1]] for n in g["shape"] if n.endswith(T) and not fine(g, n[:-1])},
           "size": {n.replace(T, " (주제)"): [round(_peak(g, n), 3), round(g["cost"][n], 2)] for n in sorted(g["scale"], key=lambda n: -_peak(g, n))}, "old": [],
           "fits": {f"{rid}:{n.replace(T, ' (주제)')}": [round(f[1], 1), round(f[2], 2)] for (rid, n), f in g["raw"].items() if f[2] > 0.25}}
    for r in q("SELECT src, data FROM joint_req WHERE geo=? AND src LIKE 'old:%'", (geo,)):
        s = json.loads(r["data"])["series"]
        new = get(list(s), geo, False, "term")["series"] if all(n in g["comp"] for n in s) else {}
        def lvl(ser, n):   # 최근 1년 평균, 그 묶음 합을 100으로
            tot = sum(sum(v for _, v in sorted(ser[m].items())[-52:]) for m in ser) or 1
            return round(sum(v for _, v in sorted(ser[n].items())[-52:]) / tot * 100, 1)
        out["old"].append({n: [lvl(s, n), lvl(new, n) if n in new else None] for n in s})
    return out
