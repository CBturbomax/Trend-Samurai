"""DataXAPI(유료, 키 하나·로그인 없음) — 더우인 지수(巨量算数)·샤오홍슈 蒲公英 검색 지수.
키는 Railway 변수 DATAXAPI_KEY. 받은 응답은 그대로 /data/dataxapi/ 에 남겨 같은 걸 두 번 사지 않게 함."""
import datetime as dt
import json
import os
from pathlib import Path

import requests

from . import config as C

BASE = "https://api.dataxapi.com"
RAW = Path(C.DB_PATH).parent / "dataxapi"
PATHS = {"dy": "/v1/douyin/index/keywords/history", "xhs": "/v1/xiaohongshu/pgy/keywords/history"}
MAXP = {"dy": "0.01", "xhs": "0.05"}   # 이 값보다 비싼 호출은 서버가 거절(X-Max-Price)


def key():
    return (os.environ.get("DATAXAPI_KEY") or os.environ.get("DATAXAPI_API_KEY") or "").strip()


def _h(extra=None):
    h = {"Authorization": "Bearer " + key(), "Accept": "application/json"}
    h.update(extra or {})
    return h


def account():
    r = requests.get(BASE + "/v1/account", headers=_h(), timeout=30)
    return {"http": r.status_code, "body": r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:300]}


def catalog(kind):
    cap = {"dy": "douyin.index.keywords.history", "xhs": "xiaohongshu.pgy.keywords.history"}[kind]
    r = requests.get(BASE + "/v1/catalog/capabilities/" + cap, timeout=30)
    try:
        return r.json()
    except Exception:
        return {"http": r.status_code, "text": r.text[:500]}


def history(kind, word, since, until):
    """한 번 부르면 돈이 나감 → 응답을 통째로 파일에 남김."""
    RAW.mkdir(parents=True, exist_ok=True)
    if kind == "xhs":   # 샤오홍슈: 키워드 하나, 기간은 플랫폼이 정함(최근 약 3달) · GET
        body = {"keywords": [word], "since": "", "until": ""}
        r = requests.get(BASE + PATHS[kind], headers=_h({"X-Max-Price": MAXP[kind]}), params={"keyword": word}, timeout=120)
    else:
        body = {"keywords": [word], "since": since + "T00:00:00Z", "until": until + "T00:00:00Z"}
        r = requests.post(BASE + PATHS[kind], headers=_h({"Content-Type": "application/json", "X-Max-Price": MAXP[kind]}),
                          data=json.dumps(body, ensure_ascii=False).encode(), timeout=120)
    try:
        j = r.json()
    except Exception:
        j = {"http": r.status_code, "text": r.text[:500]}
    f = RAW / f"{kind}_{dt.datetime.utcnow():%Y%m%d%H%M%S}.json"
    f.write_text(json.dumps({"req": body, "http": r.status_code, "resp": j}, ensure_ascii=False))
    return f.name, r.status_code, j


def saved():
    return sorted(p.name for p in RAW.glob("*.json")) if RAW.exists() else []


def load(name):
    return json.loads((RAW / name).read_text())


def summary(resp):
    """응답 → 주별 평균(월요일 시작)과 첫·끝 날짜, 고점."""
    out = {}
    dat = (resp or {}).get("data") or {}
    items = dat.get("items") or ([dat["item"]] if dat.get("item") else [])
    for it in items:
        pts = it.get("points") or []
        keys = [k for k in pts[0].keys() if k != "date"] if pts else []
        days = {}
        for p in pts:
            d = (p.get("date") or "")[:10]
            if d:
                days[d] = {k: p.get(k) for k in keys}
        first = {k: min((d for d, v in days.items() if v.get(k) is not None), default=None) for k in keys}
        wk = {}
        for d, v in days.items():
            mon = (dt.date.fromisoformat(d) - dt.timedelta(days=dt.date.fromisoformat(d).weekday())).isoformat()
            for k, x in v.items():
                if x is not None:
                    wk.setdefault(k, {}).setdefault(mon, []).append(x)
        weeks = {k: {w: round(sum(a) / len(a)) for w, a in sorted(m.items())} for k, m in wk.items()}
        peak = {k: max(m.items(), key=lambda kv: kv[1]) if m else None for k, m in weeks.items()}
        out[it.get("keyword")] = {"days": len(days), "first_nonnull": first,
                                 "range": [min(days) if days else None, max(days) if days else None],
                                 "peak_week": peak, "last20_weeks": {k: dict(list(m.items())[-20:]) for k, m in weeks.items()},
                                 "weeks": weeks}
    return out


def import_saved():
    """이미 받아 둔 더우인 응답(dy_*.json)을 키워드 주간 값으로 넣음(gprop=douyin, geo=CN, 그 주 하루 평균 검색 지수).
    추가 호출 없음. 중국어 검색어(meta zh:{kid})로 키워드를 찾음."""
    from .db import q, x
    zh = {}
    for r in q("SELECT key, value FROM meta WHERE key LIKE 'zh:%'"):
        try:
            zh[json.loads(r["value"])["term"]] = int(r["key"][3:])
        except Exception:
            pass
    n = 0
    for name in saved():
        if not name.startswith("dy_"):
            continue
        d = load(name)
        if d.get("http") != 200:
            continue
        for it in (((d.get("resp") or {}).get("data") or {}).get("items") or []):
            kid = zh.get(it.get("keyword"))
            if not kid:
                continue
            wk = {}
            for p in it.get("points") or []:
                v, day = p.get("search_index"), (p.get("date") or "")[:10]
                if v is None or not day:
                    continue
                dd = dt.date.fromisoformat(day)
                wk.setdefault((dd - dt.timedelta(days=dd.weekday())).isoformat(), []).append(v)
            ks = sorted(wk)
            while ks and not any(wk[ks[0]]):   # 값이 생기기 전 0만 있는 주는 뺌
                ks.pop(0)
            for w in ks:
                a = wk[w]
                x("INSERT OR REPLACE INTO trends_w VALUES(?,?,?,?,?,?,?)",
                  (kid, "douyin", "CN", w, float(round(sum(a) / len(a))), len(a) if len(a) < 7 else 0, name))   # 덜 찬 주는 받은 날 수
                n += 1
    return n


# ── 쇼핑몰(틱톡샵 등) 시험 호출 ── 한 번 상한 0.01달러 × 최대 100번 = 많아도 1달러
SHOP_MAX = "0.01"
SHOP_CALLS = 100


def shop(method, path, params=None):
    """같은 조건으로 받아 둔 게 있으면 다시 사지 않음. 횟수는 부르기 전에 셈(실패해도 셈)."""
    from .db import q, x
    import time
    if not path.startswith("/v1/tiktok") or ".." in path:
        raise ValueError("틱톡 경로만")
    req = {"method": method, "path": path, "params": params or {}}
    for n in saved():
        if n.startswith("shop_"):
            d = load(n)
            if d.get("http") == 200 and d.get("req") == req:
                return n, 200, d["resp"]
    k = "dx:shop:calls"
    used = int((q("SELECT value FROM meta WHERE key=?", (k,)) or [{"value": "0"}])[0]["value"] or 0)
    if used >= SHOP_CALLS:
        raise RuntimeError("시험 호출 한도(1달러) 끝")
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, str(used + 1), time.time()))
    RAW.mkdir(parents=True, exist_ok=True)
    h = _h({"X-Max-Price": SHOP_MAX})
    if method == "GET":
        r = requests.get(BASE + path, headers=h, params=params, timeout=120)
    else:
        r = requests.post(BASE + path, headers=h, json=params or {}, timeout=120)
    try:
        j = r.json()
    except Exception:
        j = {"text": r.text[:500]}
    f = RAW / f"shop_{used + 1:03d}.json"
    f.write_text(json.dumps({"req": req, "http": r.status_code, "resp": j}, ensure_ascii=False))
    return f.name, r.status_code, j


def shop_test(word="medicube"):
    """틱톡샵 시험(한 번만): 검색 → 공식 매장 → 매장 상품 → 상세·리뷰. 결과는 로그(DXSHOP)와 /data/dataxapi/shop_*.json."""
    from .db import q, x
    import time
    k = "dx:shop:test:" + word
    if not key() or q("SELECT 1 FROM meta WHERE key=?", (k,)):
        return
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, "1", time.time()))

    def log(*a):
        print("DXSHOP", *[v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in a], flush=True)

    def items(path, **p):
        name, code, j = shop("GET", "/v1/tiktok/shop/" + path, p)
        d = j.get("data") or {}
        its = d.get("items") or ([d["item"]] if d.get("item") else [])
        log(path, code, name, {"n": len(its), "page": j.get("page"), "warn": j.get("warnings"), "bill": (j.get("meta") or {}).get("billing"),
                               "err": None if code == 200 else str(j)[:300]})
        return its, (j.get("page") or {})

    def row(i):
        return [i.get("id"), (i.get("title") or "")[:60], i.get("price"), i.get("rating"), i.get("metrics"), i.get("shop")]
    try:
        its, _ = items("products/search", query=word)
        for i in its:
            log("S", row(i))
        shops = {}
        for i in its:
            s = i.get("shop") or {}
            if s.get("id") and word in (s.get("name") or "").lower():
                shops[s["id"]] = shops.get(s["id"], 0) + ((i.get("metrics") or {}).get("sold") or 0)
        if not shops:
            log("매장 못 찾음")
            return
        sid, cur, prods = max(shops, key=shops.get), None, []
        for _ in range(10):
            its, pg = items("sellers/products/list", id=sid, **({"cursor": cur} if cur else {}))
            prods += its
            cur = pg.get("next_cursor")
            if not cur or not pg.get("has_more"):
                break
        for i in prods:
            log("P", row(i))
        if prods:
            top = max(prods, key=lambda i: (i.get("metrics") or {}).get("sold") or 0)
            its, _ = items("products/get", id=top["id"])
            log("G", str(its)[:1500])
            its, _ = items("products/reviews/list", id=top["id"])
            for i in its:
                log("R", {a: (b if not isinstance(b, str) else b[:40]) for a, b in i.items() if a not in ("images", "author")})
        log("끝")
    except Exception as e:
        log("오류", repr(e)[:300])
