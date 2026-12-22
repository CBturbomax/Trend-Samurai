"""'크기 비교': 여러 키워드를 같은 기준(보이는 것 중 최고=100)으로 겹쳐 봄.

구글은 요청마다 그 안의 최고를 100으로 맞춰서, 따로 받은 키워드끼리는 높이 비교가 안 됨. 같은 요청에 든 키워드끼리만 비율을 앎.
그래서(12/22 고침, 예전엔 묶음마다 따로 저장해 조합이 바뀌면 전부 다시 물었음):

1) 구글에 물은 원자료를 joint_req 표에 한 번만 저장하고 지우지 않음(예전 묶음 결과도 그대로 옮겨 씀).
2) 같은 요청에 든 키워드끼리 비율로 잇고(A-B, B-C 를 알면 A-C 도 앎), 가장 정확한 길로 모두 같은 기준에 맞춤.
   → 한 번 이어진 키워드는 어떤 조합이든 바로 그림. 새로 묻는 건 아직 안 이어진 키워드뿐.
3) 모양(주간 선)은 매주 따로 받는 흐름 값(trends_w)을 쓰고 joint_req 에서는 '크기'만 가져옴 → 새 주가 붙어도 다시 묻지 않음.
4) 크기가 아주 다르면 작은 쪽이 0~1로 뭉개지므로, 크기가 비슷한 '다리' 키워드를 골라 같이 물음.
5) 매주 흐름 값을 받을 때 작은 다리 키워드 하나를 같은 요청에 얹음(bridge_for) → 구글 요청을 늘리지 않고 전 키워드가 차츰 이어짐.

구글이 이 서버를 자주 막아서: 막혀 쉬는 중이면 묻지 않고, 직전 요청과 90초는 띄우고, 실패하면 30분 쉼. 요청 뒤엔 일반 수집 줄도 간격만큼 미룸.
"""
import datetime as dt
import heapq
import json
import statistics
import threading
import time

from . import autotune
from .db import q, x
from .sources import trends

FAIL_WAIT = 1800
GEOS = ("WW", "US")
SPIKE = ("2026-03-15", "2026-07-05")   # 상관없는 키워드 수십 개가 같이 튄 구간 → 크기 계산에서 뺌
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


def _terms(name):
    ts = [r["term"] for r in q("SELECT v.term FROM variants v JOIN keywords k ON k.id=v.keyword_id WHERE k.name=? ORDER BY v.rowid", (name,))]
    return ts or [name]


def _save(geo, src, series, terms):
    x("INSERT OR REPLACE INTO joint_req(geo,at,src,data) VALUES(?,?,?,?)",
      (geo, time.time(), src, json.dumps({"series": series, "terms": terms}, ensure_ascii=False)))
    g = graph(geo, True)
    fill = {n: s for n, s in series.items() if (g["raw"].get((g["last"], n)) or (0, 0))[1] >= 3}
    fill_missing({"geo": geo, "series": fill})


# ── 이어 붙이기 ──────────────────────────────────────────
def _fit(raw, shape):
    """요청 속 값(raw) = 모양(shape) × m. → (m, 평균 raw 값, 어긋난 정도)"""
    ws = [w for w in raw if w in shape and not SPIKE[0] <= w <= SPIKE[1]]
    if len(ws) < 52:
        return None
    a, b = sum(raw[w] for w in ws), sum(shape[w] for w in ws)
    if a <= 0 or b <= 0:
        return None
    m = a / b
    return m, a / len(ws), sum(abs(raw[w] - shape[w] * m) for w in ws) / a


def _build(geo):
    reqs = [(r["id"], r["at"], r["src"], json.loads(r["data"])) for r in q("SELECT * FROM joint_req WHERE geo=? ORDER BY id", (geo,))]
    names = {n for _, _, _, d in reqs for n in d["series"]}
    kids = {r["name"]: r["id"] for r in q("SELECT id, name FROM keywords")}
    shape, at = {}, {}
    for n in names:
        if n not in kids:
            continue
        rs = q("SELECT week, value, updated_at FROM trends_w WHERE keyword_id=? AND gprop='web' AND geo=? AND partial=0", (kids[n], geo))
        own = {r["week"]: r["value"] for r in rs}
        if len(own) >= 60 and sum(1 for v in own.values() if v) >= 20:
            shape[n], at[n] = own, max(r["updated_at"] for r in rs)[:10]
            if at[n] < "2001":   # 크기 비교 값으로 채워 둔 것(fill_missing)
                at[n] = dt.date.fromtimestamp(max(t for _, t, _, d in reqs if n in d["series"])).isoformat()
        else:   # 아직 흐름 값이 없으면 요청 원자료 중 가장 또렷한 것을 모양으로
            best = max((d["series"][n] for _, _, _, d in reqs if n in d["series"]), key=lambda s: sum(s.values()) / max(1, len(s)))
            if sum(best.values()) > 0:
                shape[n] = best
                at[n] = dt.date.fromtimestamp(max(t for _, t, _, d in reqs if n in d["series"])).isoformat()
    raw, adj, bad = {}, {n: [] for n in shape}, []
    for rid, _, src, d in reqs:
        pts = []
        for n, s in d["series"].items():
            f = _fit(s, shape[n]) if n in shape else None
            if not f:
                continue
            raw[(rid, n)] = f
            if f[1] < 0.15 or (f[1] >= 3 and f[2] > 0.5):   # 거의 0 = 못 잼 · 모양이 딴판 = 엉터리 표본
                if f[1] >= 0.15:
                    bad.append([src, n, round(f[2], 2)])
                continue
            pts.append((n, f[0], 1 / min(f[1], 25)))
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
    g = {"t": time.time(), "shape": shape, "at": at, "raw": raw, "adj": adj, "comp": comp, "bad": bad, "last": reqs[-1][0] if reqs else 0, "n": len(reqs),
         "main": max(size, key=size.get) if size else None, "size": size}
    g["scale"], g["cost"] = _walk(g, _hub(g)) if g["main"] else ({}, {})
    return g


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
def get(names, geo="WW", ask=True):
    """저장된 값으로 바로. 아직 안 이어진 키워드가 있으면 있는 것부터 주고(missing) 뒤에서 그것만 받음."""
    names = list(dict.fromkeys(names))
    g = graph(geo)
    by = {}
    for n in names:
        if n in g["comp"]:
            by.setdefault(g["comp"][n], []).append(n)
    have = max(by.values(), key=len) if by else []
    out = {"geo": geo, "series": {}}
    if have:
        scale, cost = _walk(g, have[0])
        ser = {n: {w: v * scale[n] for w, v in g["shape"][n].items()} for n in have}
        mx = max((v for s in ser.values() for v in s.values()), default=0) or 1
        out["series"] = {n: {w: round(v / mx * 100, 2) for w, v in sorted(ser[n].items())} for n in have}
        out["at"] = min(g["at"][n] for n in have)
        out["rough"] = [n for n in have if g["cost"].get(n, cost[n]) > ROUGH]
    miss = [n for n in names if n not in have]
    if miss:
        lone = have and g["comp"][have[0]] != g["main"] and _tried(geo, have[0]) >= 2   # 같이 보는 쪽을 큰 덩어리에 못 이음
        none = miss if lone else [n for n in miss if _tried(geo, n) >= 2]
        need = [n for n in miss if n not in none]
        out["none"] = none
        if need:
            out.update(missing=need, pending=True)
            wait = _wait_until(geo)
            if wait > time.time():
                out["blocked"] = int(wait)
            elif ask:
                _start(geo, need, have)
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
        if n in avoid or c > 0.6:
            continue
        ts = _terms(n)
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
            br = _pick(g, near, target.get(grp[0]), avoid | set(grp)) if g["main"] else None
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
    _save(geo, f"ask:{time.time():.0f}:{'|'.join(grp)}", series, terms)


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


# ── 흐름 값이 아직 없는 키워드 먼저 채우기 ─────────────────────
def fill_missing(out):
    """아직 구글 줄을 기다리는 키워드의 '흐름 비교' 주간 선을, 크기 비교로 이미 받아 둔 값으로 먼저 채움.

    같은 구글 주간 값이라 자기 최고를 100으로 다시 맞추면 흐름은 같음. updated_at 을 옛날로 적어
    원래 수집은 그대로 진행되고, 받으면 통째로 바뀜. 이미 받은 자료는 건드리지 않음."""
    for n, s in (out.get("series") or {}).items():
        kid = q("SELECT id FROM keywords WHERE name=?", (n,))
        mx = max(s.values(), default=0)
        if not kid or mx <= 0:
            continue
        kid = kid[0]["id"]
        if q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop='web' AND geo=? LIMIT 1", (kid, out["geo"])):
            continue
        for w, v in s.items():
            x("INSERT OR IGNORE INTO trends_w VALUES(?,?,?,?,?,?,?)",
              (kid, "web", out["geo"], w, round(v / mx * 100, 1), 0, "2000-01-01T00:00:00+00:00"))
        print("joint fill:", n, out["geo"], len(s), flush=True)


def fill_all():
    """서버 시작 때: 저장돼 있는 크기 비교 값으로 빈 키워드를 채움."""
    for geo in GEOS:
        g = graph(geo)
        for n, s in g["shape"].items():
            if max((r[1] for (_, m), r in g["raw"].items() if m == n), default=0) >= 1:
                fill_missing({"geo": geo, "series": {n: s}})


def state(geo):
    """점검용: 이어진 키워드 수, 못 믿어 뺀 값, 예전 묶음 결과와 지금 값 비교."""
    g = graph(geo)
    out = {"requests": g["n"], "linked": sum(1 for c in g["comp"].values() if c == g["main"]), "groups": sorted(g["size"].values(), reverse=True),
           "keywords": q("SELECT COUNT(*) n FROM keywords")[0]["n"], "running": sorted(_RUN), "want": [a for a, _ in _WANT.get(geo, [])],
           "wait": max(0, int(_wait_until(geo) - time.time())), "bad": g["bad"],
           "size": {n: [round(_peak(g, n), 3), round(g["cost"][n], 2)] for n in sorted(g["scale"], key=lambda n: -_peak(g, n))}, "old": []}
    for r in q("SELECT src, data FROM joint_req WHERE geo=? AND src LIKE 'old:%'", (geo,)):
        s = json.loads(r["data"])["series"]
        new = get(list(s), geo, False)["series"] if all(n in g["comp"] for n in s) else {}
        def lvl(ser, n):   # 최근 1년 평균, 그 묶음 합을 100으로
            tot = sum(sum(v for _, v in sorted(ser[m].items())[-52:]) for m in ser) or 1
            return round(sum(v for _, v in sorted(ser[n].items())[-52:]) / tot * 100, 1)
        out["old"].append({n: [lvl(s, n), lvl(new, n) if n in new else None] for n in s})
    return out
