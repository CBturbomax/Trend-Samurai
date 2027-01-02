"""더우인 브랜드 화면(/douyin) 자료: 업종별 주간 순위(업종마다 30위까지) + 등록한 검색어의 검색량.

- 순위 2021-01 ~ 2026-11 첫 주: seed/douyin_brand.json.gz (공개 기록 SnailDev/douyin-hot-hub 를 주마다 하나로 정리)
- 그 뒤: 서버가 하루 한 번 더우인 앱의 순위 주소를 받아 새 주만 dy_brand 에 적음(로그인·비용 없음). 사이에 빠진 주는 한 번만 다시 물어봄.
- 화면에는 분기·월로 평균 내어 다시 매긴 순위만 보냄. 못 받은 기간은 비워 둠(blank).
- 이름·짧은 설명: seed/dybrand_ko.tsv(중국어→친숙한 이름, 설명), 없으면 seed/zh_hangul.txt(한자 소리)로 적음.
- 검색량: trends_w 의 더우인 지수(주간) + seed/douyin_words.json.gz(급등 화면에서만 쓰는 검색어)를 월평균으로.
"""
import collections
import datetime as dt
import gzip
import json
import re
import statistics
import threading
import time
import traceback

import requests

from . import config as C
from .db import q, x

BASE = "https://aweme.snssdk.com/aweme/v1/hotsearch/brand/billboard/"
PARAMS = {"device_platform": "android", "version_name": "13.2.0", "version_code": "130200", "aid": "1128"}
HEAD = {"User-Agent": "okhttp3"}
CATS = {"美妆": (12, "화장품"), "食品饮料": (14, "식음료"), "餐饮": (32, "외식"), "服饰鞋帽": (16, "옷·신발"), "奢侈品": (34, "명품"),
        "母婴": (20, "유아·완구"), "家用电器": (28, "가전"), "日化": (13, "생활용품"), "大健康": (27, "건강"), "手机": (11, "휴대폰"),
        "汽车": (10, "자동차"), "游戏": (999, "게임"), "酒旅": (21, "여행")}
SEED = C.ROOT / "seed"
GAP = 2
KEEP = 6 * 3600   # 만든 답을 다시 쓰는 시간
LOCK = threading.Lock()
_OUT = {"at": 0}   # b 화면 자료, s 주간 검색 지수, r 주간 순위 — 셋 다 압축해 둔 것
_BUILD = threading.Lock()
LASTW = {}   # 검색어 → (마지막 주, 합쳐지는 검색어), dyget 이 묵은 것부터 다시 받는 데 씀
FAKE = re.compile("测试|^美妆账号$")   # 순위에 섞여 나온 더우인 내부 시험 계정
_WK = {}   # 이름 → {주: 검색 지수}, 눌러서 보는 주간 차트용(_search 가 채움)


def init():
    x("CREATE TABLE IF NOT EXISTS dy_brand(cat TEXT, week TEXT, names TEXT, at TEXT, PRIMARY KEY(cat, week))")


class NoRank(Exception):
    """더우인이 그 업종 순위를 비워서 줌(고장이 아니라 이번 주 순위가 없음)."""


def parse(j):
    """응답 → (주 시작일, [이름…순위대로]). 모양이 다르면 ValueError, 비어 있으면 NoRank."""
    if not j.get("status_code") and not (j.get("weekly_info") or {}).get("start_date") and not j.get("brand_list"):
        raise NoRank
    week = str((j.get("weekly_info") or {}).get("start_date") or "")
    if not dt.date(2021, 1, 1) < dt.date.fromisoformat(week) <= dt.date.today():
        raise ValueError("주 날짜가 이상함 " + week)
    names = [str(b["name"]).strip() for b in sorted(j.get("brand_list") or [], key=lambda b: b.get("rank") or 99)]
    if len(names) < 10 or not all(names):
        raise ValueError(f"브랜드 {len(names)}개뿐")
    return week, names[:30]


def fetch(cid, week=None):
    for i in range(3):   # 통신 오류·깨진 답은 잠깐 쉬고 다시
        try:
            r = requests.get(BASE, params={**PARAMS, "category_id": cid, **({"start_date": week} if week else {})}, headers=HEAD, timeout=25)
            r.raise_for_status()
            return parse(r.json())
        except (requests.RequestException, ValueError):
            if i == 2:
                raise
            time.sleep(GAP * 5 * (i + 1))


def _save(cat, week, names):
    return x("INSERT OR IGNORE INTO dy_brand VALUES(?,?,?,?)", (cat, week, json.dumps(names, ensure_ascii=False), dt.datetime.utcnow().isoformat()[:19])).rowcount


def _meta(k, v=None):
    if v is not None:
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, json.dumps(v, ensure_ascii=False), time.time()))
        return v
    r = q("SELECT value FROM meta WHERE key=?", (k,))
    return json.loads(r[0]["value"]) if r else None


def update():
    """업종마다 지금 순위를 받고, 사이에 빠진 주를 메움."""
    if not LOCK.acquire(blocking=False):
        return {"busy": True}
    try:
        init()
        new, errs, got, empty = 0, [], {}, []
        for cat, (cid, _) in CATS.items():
            try:
                got[cat], names = fetch(cid)
                new += _save(cat, got[cat], names)
            except NoRank:
                empty.append(CATS[cat][1])
            except Exception as e:
                errs.append(f"{cat}: {type(e).__name__} {str(e)[:80]}")
            time.sleep(GAP)
        if got:   # 빠진 주: 날짜를 넣어 물어보고, 답의 날짜가 물어본 주와 같을 때만 적음. 한 번 물어본 주는 다시 묻지 않음
            tried = set(_meta("dybrand:tried") or [])
            last = dt.date.fromisoformat(max(got.values()))
            have = {(c, w) for c, ws in _weeks().items() for w in ws}
            for w in [(last - dt.timedelta(days=7 * i)).isoformat() for i in range(1, 13)]:
                miss = [c for c in got if (c, w) not in have]
                if not miss or w in tried:
                    continue
                for i, cat in enumerate(miss):
                    time.sleep(GAP)
                    try:
                        gw, names = fetch(CATS[cat][0], w)
                    except Exception:
                        gw = None
                    if gw == w:
                        new += _save(cat, gw, names)
                    elif i == 0:   # 첫 업종부터 지난 주를 안 주면 나머지도 안 줌
                        break
                tried.add(w)
            _meta("dybrand:tried", sorted(tried)[-60:])
        return _meta("dybrand:state", {"at": dt.datetime.utcnow().isoformat()[:16], "week": max(got.values(), default=None), "ok": len(got), "new": new, "empty": empty, "errs": errs})
    finally:
        LOCK.release()
        _OUT["at"] = min(_OUT["at"], 1)   # 다음 손님에게는 있던 것을 주고 뒤에서 새로 만듦


def _weeks():
    d = json.loads(gzip.decompress((SEED / "douyin_brand.json.gz").read_bytes()))
    n = d["names"]
    w = {c: {k: [n[i] for i in v] for k, v in ws.items()} for c, ws in d["weeks"].items()}
    for r in q("SELECT cat, week, names FROM dy_brand"):
        w.setdefault(r["cat"], {})[r["week"]] = json.loads(r["names"])
    return {c: {k: [z for z in v if not FAKE.search(z)] for k, v in ws.items()} for c, ws in w.items()}


def _namer():
    ko, same, snd = {}, {}, {}
    for line in open(SEED / "dybrand_ko.tsv", encoding="utf-8"):
        p = line.rstrip("\n").split("\t")
        if len(p) >= 2 and not line.startswith("#"):
            (same if p[1].startswith("=") else ko)[p[0]] = p[1].lstrip("=")
    for line in open(SEED / "dyword_ko.tsv", encoding="utf-8"):   # 검색량 화면에만 있는 브랜드도 같은 이름으로 이어지게
        p = line.rstrip("\n").split("\t")
        if len(p) >= 2 and not line.startswith("#") and p[0] not in same:
            ko.setdefault(p[0], p[1])
    for line in open(SEED / "zh_hangul.txt", encoding="utf-8"):
        h, cs = line.rstrip("\n").split("\t")
        snd.update(dict.fromkeys(cs, h))

    def name(z):
        z = same.get(z, z)
        if z in ko:
            return ko[z]
        zh = re.findall(r"[\u4e00-\u9fff]", z)
        return "".join(snd.get(c, "") for c in zh) or re.sub(r"[\u4e00-\u9fff]", "", z).strip() or "이름 모름"
    return name


def _month(w):
    return "2021-01" if w < "2021" else w[:7]


def _quarter(w):
    m = _month(w)
    return f"{(int(m[5:]) + 2) // 3}Q{m[2:4]}"


def _months(a, b):
    return [m for y in range(int(a[:4]), int(b[:4]) + 1) for m in (f"{y}-{i:02d}" for i in range(1, 13)) if a <= m <= b]


def _ranks():
    W, name = _weeks(), _namer()
    M = _months("2021-01", _month(max(max(v) for v in W.values())))
    Q = list(dict.fromkeys(_quarter(m + "-01") for m in M))
    D, B = {}, {}
    for cat, (_, title) in CATS.items():
        ws, rows, blank = W.get(cat), {}, []
        if not ws:
            continue
        for u, (keys, f) in enumerate(((Q, _quarter), (M, _month))):
            by = collections.defaultdict(list)
            for w, names in ws.items():
                r = {}
                for i, z in enumerate(names):
                    r.setdefault(name(z), i + 1)
                by[f(w)].append(r)
            for i, k in enumerate(keys):
                rs = by.get(k, [])
                avg = {b: sum(r.get(b, 31) for r in rs) / len(rs) for b in {b for r in rs for b in r}}
                for n, b in enumerate(sorted(avg, key=lambda b: (avg[b], b))[:30]):
                    rows.setdefault(b, [[0] * len(Q), [0] * len(M)])[u][i] = n + 1
            on = [i for i, k in enumerate(keys) if by.get(k)]
            blank.append([i for i in range(on[0], on[-1]) if i not in on])
        D[title] = {b: v for b, v in rows.items() if any(0 < n <= 10 for s in v for n in s)}
        B[title] = {"blank": blank, "from": min(ws), "last": max(ws)}
    return {"D": D, "K": [Q, M], "B": B}


SUB = "2023-01-02"   # 이 주부터 지수가 '그 낱말이 들어간 검색'을 모두 셈. 그전에는 낱말마다 따로


def _union(ws, cut=()):
    """같은 브랜드 낱말들(ws)을 겹치지 않게 더하고, 뜻이 다른 긴 말(cut)은 빼는 계수. 다른 낱말을 품은 긴 낱말은 이미 세어졌으니 0,
    두 낱말을 함께 품었으면(삼양 + 불닭볶음면) 두 번 세어졌으니 한 번 뺌. cut 은 그것을 품은 낱말 수만큼 뺌(아이마 - 산후조리원 '아이마네')."""
    n = {w: w.replace(" ", "").lower() for w in (*ws, *cut)}
    top = [w for w in ws if not any(v != w and n[v] in n[w] for v in ws)]
    k = {w: 1 if w in top else 1 - sum(n[t] in n[w] for t in top) for w in ws}
    return {**k, **{w: -sum(n[t] in n[w] for t in top) for w in cut}}


def _pairs():
    """dyword_merge.tsv → [(검색어, 대표 검색어, 화면 이름, 종류)]. 종류: '+' 합침, '-' 뺌, '!' 뺌(값을 받기 전에는 브랜드를 안 보여 줌)."""
    out = []
    for line in open(SEED / "dyword_merge.tsv", encoding="utf-8"):
        p = line.rstrip("\n").split("\t")
        if len(p) >= 3 and not line.startswith("#"):
            out.append((p[0], p[1], p[2].lstrip("-!"), p[2][0] if p[2][0] in "-!" else "+"))
    return out


def _merge(W):
    """검색어를 주마다 합치고 뺌. 마지막 주가 다르면 짧은 쪽에서 끊고, 8주 넘게 뒤처진 낱말은 아예 안 씀(끝에서 값이 꺾여 보이지 않게).
    → ({대표: [합친 이름]}, {대표: [뺀 이름]}, 지금 값에 실제로 쓰인 낱말)"""
    far = lambda a, b: (dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days
    add, hold = collections.defaultdict(list), set()
    for w, z, name, kind in _pairs():
        if kind == "!" and w not in W:
            hold.add(z)
        v = W.pop(w, None)
        if v and W.get(z):
            add[z].append((name, v, w, kind))
    for z in hold:
        W.pop(z, None)
    plus, minus, live = {}, {}, {z for z in W if z not in add}
    for z, l in add.items():
        if z not in W:
            continue
        g = {z: W[z], **{w: v for _, v, w, _ in l}}
        cut = {w for _, _, w, kind in l if kind != "+"}
        memo = {}

        def coef(has):   # 그 주에 값이 있는 낱말끼리만 따짐(짧은 말이 아직 수록되기 전 주를 잃지 않게)
            return memo.get(has) or memo.setdefault(has, _union([a for a in has if a not in cut], [a for a in has if a in cut]))
        top = max(max(v) for v in g.values())
        g = {a: v for a, v in g.items() if far(top, max(v)) <= 56 or a == z}
        now = {a for a, k in coef(tuple(g)).items() if k}   # 계수가 0인 낱말(긴 말)은 묵어도 됨
        end = min(max(g[a]) for a in now)
        live |= now

        def tot(w):
            has = tuple(a for a in g if g[a].get(w))
            if w < SUB:
                return sum(g[a][w] for a in has if a not in cut)
            return max(0, sum(g[a][w] * k for a, k in coef(has).items()))
        W[z] = {w: tot(w) for w in sorted({w for a, v in g.items() if a not in cut for w in v}) if w <= end}
        for o, ks in ((plus, "+"), (minus, "-!")):
            ns = [n for n, _, w, kind in l if kind in ks and w in g]
            if ns:
                o[z] = ns
    return plus, minus, live


def _search():
    """급등 검색어의 하루 평균 검색량, 월별(2020-01부터 — 2021년 YoY 계산용).
    G = 최근 13주 중간값 / 1년 전 같은 13주 중간값 - 1. 중간값이라 한두 주 튄 것은 안 잡힘. 1년 전이 500 미만이면 없음."""
    info = {}
    for line in open(SEED / "dyword_ko.tsv", encoding="utf-8"):
        p = line.rstrip("\n").split("\t")
        if len(p) >= 2 and not line.startswith("#"):
            info[p[0]] = (p[1], p[3] if len(p) > 3 else "")
    f = SEED / "douyin_words.json.gz"   # 키워드로 등록하지 않고 여기서만 쓰는 검색어(주간)
    W = {z: dict(v) for z, v in json.loads(gzip.decompress(f.read_bytes())).items()} if f.exists() else {}
    by = collections.defaultdict(dict)
    for r in q("SELECT keyword_id k, week, value FROM trends_w WHERE gprop='douyin' AND geo='CN' AND partial=0 AND value IS NOT NULL"):
        by[r["k"]][r["week"]] = r["value"]
    ko = {}
    for r in q("SELECT id, name FROM keywords"):
        if r["id"] in by:
            z = json.loads((q("SELECT value FROM meta WHERE key=?", (f"zh:{r['id']}",)) or [{"value": "{}"}])[0]["value"] or "{}")
            t = z.get("term") or r["name"]
            W[t] = {**W.get(t, {}), **by[r["id"]]}
            ko[t] = z.get("ko") or r["name"]
    from . import dyget
    mg = {w: z for w, z, _, _ in _pairs()}
    for z, v in dyget.load().items():   # 무료 크레딧으로 저절로 받은 값(app/dyget.py)이 더 새것
        if z in W or z in info or z in mg:
            W[z] = {**W.get(z, {}), **(v.get("w") or {})}   # 비어 있으면 더우인에 없는 말(아주 적음)
    ends = {z: max(v) for z, v in W.items() if v}
    plus, minus, live = _merge(W)
    W = {z: v for z, v in W.items() if v and (z in info or z in ko)}   # 이름을 안 적은 낱말(빼 둔 별칭)은 브랜드로 안 보여 줌
    LASTW.clear()
    LASTW.update({z: (e, mg.get(z, z)) for z, e in ends.items() if z in live and mg.get(z, z) in W})
    if not W:
        return {"K": [], "D": {}, "G": {}, "V": {}, "C": {}, "M": {}, "X": {}, "last": None}
    nm = lambda z: (info.get(z) or (ko.get(z) or z,))[0]
    M, X = {nm(z): [nm(z), *l] for z, l in plus.items()}, {nm(z): l for z, l in minus.items()}
    last = max(max(v) for v in W.values())
    K = _months("2020-01", last[:7])
    D, G, V, cats, wks = {}, {}, {}, {}, {}   # V = 최근 13주 중간값(검색량 순서)
    for z, v in W.items():
        name, cats_ = info.get(z) or (ko.get(z) or z, "")
        if name in D:   # 같은 이름이 둘이면 덮어쓰지 않고 검색어를 붙여 둘 다 보임
            name = f"{name} ({z})"
        m = collections.defaultdict(list)
        for w, n in v.items():
            m[w[:7]].append(n)
        D[name] = [round(sum(m[k]) / len(m[k])) if k in m else None for k in K]
        cats[name] = cats_
        wks[name] = v
        end = max(v)   # 검색어마다 받은 날이 달라 저마다 마지막 주부터 셈. 8주 넘게 묵은 것은 뺌
        if (dt.date.fromisoformat(last) - dt.date.fromisoformat(end)).days > 56:
            continue
        wk = [(dt.date.fromisoformat(end) - dt.timedelta(days=7 * i)).isoformat() for i in range(65)]
        V[name] = round(statistics.median(v[w] for w in wk[:13] if w in v))
        now, old = ([v[w] for w in s if w in v] for s in (wk[:13], wk[52:]))
        if len(now) >= 10 and len(old) >= 10 and statistics.median(old) >= 500:
            G[name] = round(statistics.median(now) / statistics.median(old) - 1, 3)
    _WK.update(wks)
    return {"K": K, "D": D, "G": G, "V": V, "C": cats, "M": M, "X": X, "last": last}


def _about():
    """이름 → 짧은 설명. 두 파일에 다 있으면 dybrand_ko 것."""
    d = {}
    for f in ("dyword_ko.tsv", "dybrand_ko.tsv"):
        for line in open(SEED / f, encoding="utf-8"):
            p = line.rstrip("\n").split("\t")
            if len(p) >= 3 and p[2] and not line.startswith("#"):
                d[p[1]] = p[2]
    return d


def _tick():
    """이름 → 상장사와 티커."""
    return dict(l.rstrip("\n").split("\t") for l in open(SEED / "dytick.tsv", encoding="utf-8") if "\t" in l and l[0] != "#")


def build():
    o, s = _ranks(), _search()
    show = set(s["D"]).union(*o["D"].values())
    return {**o, "S": s, "N": {b: t for b, t in _about().items() if b in show},
            "T": {b: t for b, t in _tick().items() if b in show}, "state": _meta("dybrand:state")}


def _wk_search():
    """이름 → [첫 주, [주마다 값…]] (빈 주는 null)."""
    out = {}
    for name, v in _WK.items():
        a, b = dt.date.fromisoformat(min(v)), dt.date.fromisoformat(max(v))
        ws = [(a + dt.timedelta(days=7 * i)).isoformat() for i in range((b - a).days // 7 + 1)]
        out[name] = [ws[0], [round(v[w]) if w in v else None for w in ws]]
    return out


def _wk_rank(show, words=()):
    """업종 → {W 주, N 이름, R 주마다 순위대로 이름 번호(-1은 화면에 없는 브랜드)}. words = 검색량 화면의 브랜드(10위 안에 든 적이 없어도 넣음)."""
    W, name, out = _weeks(), _namer(), {}
    for cat, (_, title) in CATS.items():
        ix, rows = {}, []
        for w in sorted(W.get(cat, {})):
            bs = [name(z) for z in W[cat][w]]
            rows.append([ix.setdefault(b, len(ix)) if b in show.get(title, ()) or b in words else -1 for b in bs])
        if rows:
            out[title] = {"W": sorted(W[cat]), "N": list(ix), "R": rows}
    return out


def _make(pack):
    with _BUILD:
        if _OUT["at"] and time.time() - _OUT["at"] < KEEP:
            return
        init()
        o = build()
        js = lambda v: pack(json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode())
        _OUT.update(b=js(o), s=js(_wk_search()), r=js(_wk_rank(o["D"], o["S"]["D"])), at=time.time())


def packed(pack, k="b"):
    """오래된 것은 일단 그대로 주고 뒤에서 새로 만듦(첫 번만 기다림)."""
    if not _OUT["at"]:
        _make(pack)
    elif time.time() - _OUT["at"] > KEEP and not _BUILD.locked():
        threading.Thread(target=_make, args=(pack,), daemon=True).start()
    return _OUT[k]


def dirty():
    """값이 새로 들어왔으니 다음에 열 때 다시 만듦."""
    if _OUT["at"]:
        _OUT["at"] = 1


def _loop():
    time.sleep(60)
    while True:
        ok = False
        try:
            s = update()
            ok = not s.get("errs") and not s.get("busy")
            print("dybrand", s, flush=True)
        except Exception:
            traceback.print_exc()
        time.sleep(24 * 3600 if ok else 3600)   # 못 받은 업종이 있으면 한 시간 뒤 다시


def start(pack):
    threading.Thread(target=packed, args=(pack,), daemon=True).start()   # 켜지자마자 만들어 두어 첫 손님도 안 기다리게
    threading.Thread(target=_loop, daemon=True, name="dybrand").start()
