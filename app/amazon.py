"""아마존 블로키 판매 이력 (키워드 blokees 의 기타 지표) — 정글스카우트 없이.

아마존은 지난 판매를 공개하지 않음 → 키파(Keepa)가 쌓아 둔 판매 순위(BSR)·평점 수 이력을
Apify 의 'Keepa Scraper' 대행(키파 키 필요 없음, 제품당 약 0.004달러)으로 받음.
- 레일웨이 변수 APIFY_TOKEN 이 있어야 돎(Apify 무료 계정: 매달 5달러 크레딧).
- 제품 목록: Apify 'Amazon Crawler' 로 아마존 미국 'blokees' 검색 결과(제목에 Blokees) — 한 달에 한 번.
  한 번 본 상품은 계속 추적(검색에서 빠져도).
- 이력: 매달 1일·16일(한국 시간) 전 상품을 다시 받음 — 키파 이력이 통째로 오므로 과거도 늘 새로 맞춤.
- 판매량 추정: 지금 아마존이 보여 주는 '지난달 N개 이상 구매' 표시와 지난 30일 평균 판매 순위로
  '순위 → 한 달 판매량' 곡선(로그-로그 직선)을 맞춰, 과거 날마다의 순위에 적용해 더함. 자체 추정(공식 수치 아님).
- 매달 무료 크레딧을 넘지 않게: 이번 달 Apify 사용액이 4.3달러를 넘으면 멈춤.
"""
import datetime as dt
import json
import math
import os
import threading
import time
from pathlib import Path

import requests

from . import config as C
from .db import q, x

API = "https://api.apify.com/v2"
KEEPA_ACTOR = "radeance~keepa-scraper"
CRAWL_ACTOR = "junglee~amazon-crawler"
SEARCHES = ["https://www.amazon.com/s?k=blokees"]
BUDGET_USD = 4.3            # 무료 5달러 안에서 멈춤
RAW_DIR = Path(C.DB_PATH).parent / "apify"
KEY = "amazon_blokees"


def _tok():
    return os.environ.get("APIFY_TOKEN", "").strip()


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _meta(k, v):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, v, time.time()))


def _mget(k):
    r = q("SELECT value, updated_at FROM meta WHERE key=?", (k,))
    return (r[0]["value"], r[0]["updated_at"]) if r else ("", 0)


def init():
    x("""CREATE TABLE IF NOT EXISTS az_prod(asin TEXT PRIMARY KEY, title TEXT, first_seen TEXT,
          monthly_sold INTEGER, price REAL, rating_count INTEGER, bsr INTEGER, category TEXT, updated_at TEXT)""")
    x("""CREATE TABLE IF NOT EXISTS az_hist(asin TEXT, kind TEXT, t TEXT, value REAL,
          PRIMARY KEY(asin, kind, t))""")   # kind: bsr | ratings | reviews | price | msold


# ───────────── Apify 호출 ─────────────
def _h():
    return {"Authorization": f"Bearer {_tok()}"}


def usage_usd():
    """이번 달 Apify 사용액(달러). 못 읽으면 None."""
    try:
        r = requests.get(f"{API}/users/me/limits", headers=_h(), timeout=30)
        r.raise_for_status()
        return float(r.json()["data"]["current"]["monthlyUsageUsd"])
    except Exception:
        return None


def _run(actor, inp, max_usd, wait_s=3600):
    """액터를 돌리고 끝나면 결과(dataset items)를 돌려줌. max_usd = 이 실행의 최대 요금."""
    r = requests.post(f"{API}/acts/{actor}/runs", headers=_h(), json=inp, timeout=60,
                      params={"maxTotalChargeUsd": max_usd})
    if r.status_code >= 400:
        raise RuntimeError(f"Apify 실행 실패 {r.status_code}: {r.text[:200]}")
    run = r.json()["data"]
    rid, ds = run["id"], run["defaultDatasetId"]
    t0 = time.time()
    while True:
        time.sleep(15)
        st = requests.get(f"{API}/actor-runs/{rid}", headers=_h(), timeout=30).json()["data"]
        if st["status"] in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            break
        if time.time() - t0 > wait_s:
            requests.post(f"{API}/actor-runs/{rid}/abort", headers=_h(), timeout=30)
            raise RuntimeError("Apify 실행이 너무 오래 걸려 멈춤")
    items, off = [], 0
    while True:
        b = requests.get(f"{API}/datasets/{ds}/items", headers=_h(), timeout=120,
                         params={"format": "json", "clean": "true", "offset": off, "limit": 500}).json()
        items += b
        if len(b) < 500:
            break
        off += 500
    return items, st["status"], st.get("usageTotalUsd")


def _save_raw(name, items):
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / f"{name}.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")


# ───────────── 제품 목록(검색) ─────────────
def discover():
    items, status, usd = _run(CRAWL_ACTOR, {
        "categoryOrProductUrls": [{"url": u} for u in SEARCHES],
        "maxItemsPerStartUrl": 400, "maxSearchPagesPerStartUrl": 10,
        "scrapeProductDetails": False, "scrapeProductVariantPrices": False,
        "maxOffers": 0, "scrapeSellers": False, "useCaptchaSolver": False,
        "proxyCountry": "AUTO_SELECT_PROXY_COUNTRY"}, max_usd=1.5, wait_s=1800)
    _save_raw("discover", items)
    today = dt.date.today().isoformat()
    n = 0
    for it in items:
        a, t = (it.get("asin") or "").strip(), it.get("title") or ""
        brand = (it.get("brand") or "").lower()
        if not a or not ("blokees" in t.lower() or "blokees" in brand):
            continue
        x("INSERT OR IGNORE INTO az_prod(asin, title, first_seen) VALUES(?,?,?)", (a, t, today))
        n += 1
    return {"status": status, "items": len(items), "blokees": n, "usd": usd}


# ───────────── 이력(키파) ─────────────
def _pts(v):
    """[{seen_at, value}] 꼴(또는 [[t, v]]) → [(iso, value)]."""
    out = []
    for p in v or []:
        if isinstance(p, dict):
            t = p.get("seen_at") or p.get("time") or p.get("date") or p.get("t")
            val = p.get("value", p.get("v"))
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            t, val = p[0], p[1]
        else:
            continue
        if t is None or val is None:
            continue
        try:
            out.append((str(t)[:19], float(val)))
        except (TypeError, ValueError):
            pass
    return out


def _find(o, *names):
    """중첩 dict 에서 이름이 맞는 첫 값."""
    if isinstance(o, dict):
        for n in names:
            if n in o and o[n] not in (None, [], {}):
                return o[n]
        for v in o.values():
            r = _find(v, *names)
            if r is not None:
                return r
    return None


def _apply(it):
    a = it.get("asin")
    if not a:
        return False
    rv = it.get("reviews") or {}
    hist = {
        "bsr": _pts(it.get("bsr_history")),
        "ratings": _pts(rv.get("rating_count_history") if isinstance(rv, dict) else None),
        "reviews": _pts(rv.get("review_count_history") if isinstance(rv, dict) else None),
        "price": _pts(it.get("buybox_price_history") or it.get("amazon_price_history") or it.get("new_price_history")),
        "msold": _pts(_find(it, "monthly_sold_history", "monthlySoldHistory")),
    }
    for kind, pts in hist.items():
        if pts:
            x("DELETE FROM az_hist WHERE asin=? AND kind=?", (a, kind))
            for t, v in pts:
                x("INSERT OR REPLACE INTO az_hist VALUES(?,?,?,?)", (a, kind, t, v))
    cat = it.get("category_tree")
    cat = (cat[0].get("name") if isinstance(cat, list) and cat and isinstance(cat[0], dict) else
           cat[0] if isinstance(cat, list) and cat else "")
    price = it.get("buybox_price") or it.get("new_price") or it.get("list_price")
    x("""INSERT INTO az_prod(asin, title, first_seen, monthly_sold, price, rating_count, bsr, category, updated_at)
         VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(asin) DO UPDATE SET title=COALESCE(excluded.title, title),
         monthly_sold=excluded.monthly_sold, price=excluded.price, rating_count=excluded.rating_count,
         bsr=excluded.bsr, category=excluded.category, updated_at=excluded.updated_at""",
      (a, it.get("title"), dt.date.today().isoformat(), it.get("monthly_sold"),
       float(price) if isinstance(price, (int, float)) else None, it.get("rating_count"),
       it.get("bsr") if isinstance(it.get("bsr"), int) else None, str(cat or "")[:80], _now()))
    return True


def pull_history(asins):
    items, status, usd = _run(KEEPA_ACTOR, {
        "identifiers": asins, "marketplace": "us", "include_price_history": True,
        "include_offers_sellers": False, "refresh_product": False, "include_variants": False,
        "raw_output": False}, max_usd=2.5, wait_s=3600)
    _save_raw("keepa", items)
    ok = sum(_apply(it) for it in items if isinstance(it, dict))
    return {"status": status, "items": len(items), "ok": ok, "usd": usd}


def refresh(force_discover=False):
    if not _tok():
        _meta(f"other:{KEY}:err", "")
        return {"ok": False, "error": "APIFY_TOKEN 없음"}
    if _mget(f"other:{KEY}:busy")[1] > time.time() - 3 * 3600 and _mget(f"other:{KEY}:busy")[0] == "1":
        return {"ok": False, "error": "이미 받는 중"}
    _meta(f"other:{KEY}:busy", "1")
    log = []
    try:
        used = usage_usd()
        if used is not None and used > BUDGET_USD:
            raise RuntimeError(f"이번 달 Apify 사용액 {used:.2f}달러 — 무료 한도 보호로 멈춤")
        last_disc = _mget(f"other:{KEY}:disc")[1]
        if force_discover or not q("SELECT 1 FROM az_prod LIMIT 1") or time.time() - last_disc > 27 * 86400:
            d = discover()
            _meta(f"other:{KEY}:disc", json.dumps(d))
            log.append(f"목록 {d['blokees']}개(검색 {d['items']}건)")
        asins = [r["asin"] for r in q("SELECT asin FROM az_prod ORDER BY asin")]
        if not asins:
            raise RuntimeError("검색에서 블로키 상품을 못 찾음")
        h = pull_history(asins)
        log.append(f"이력 {h['ok']}/{len(asins)}개({h['status']})")
        if h["ok"] < max(1, len(asins) // 3):
            raise RuntimeError(f"이력을 거의 못 받음({h['ok']}/{len(asins)}) — " + " · ".join(log))
        _meta(f"other:{KEY}:ok", f"{_now()}|{' · '.join(log)}|사용액 {usage_usd()}")
        _meta(f"other:{KEY}:err", "")
        return {"ok": True, "log": log}
    except Exception as e:
        _meta(f"other:{KEY}:err", f"{_now()}|{type(e).__name__}: {e}"[:400])
        return {"ok": False, "error": str(e)[:300], "log": log}
    finally:
        _meta(f"other:{KEY}:busy", "0")


def _due():
    """처음(이력 없음) 또는 한국 시간 매달 1일·16일 오전 7시 이후 그날 아직 안 받았으면."""
    if not _tok():
        return False
    last = _mget(f"other:{KEY}:try")[1]
    if _mget(f"other:{KEY}:err")[0]:
        return False   # 지난번 실패면 자동으로 다시 안 돌림(무료 체험 횟수 아끼기) — '지금 갱신'으로만
    if not q("SELECT 1 FROM az_hist LIMIT 1"):
        return time.time() - last > 6 * 3600
    kst = dt.datetime.utcnow() + dt.timedelta(hours=9)
    if kst.day not in (1, 16) or kst.hour < 7:
        return False
    return time.time() - last > 20 * 3600


def _loop():
    time.sleep(60)
    while True:
        try:
            if _due():
                _meta(f"other:{KEY}:try", _now())
                refresh()
        except Exception:
            pass
        time.sleep(1800)


def start():
    threading.Thread(target=_loop, daemon=True, name="amazon-blokees").start()


# ───────────── 월별 집계 ─────────────
def _daily(pts, until):
    """계단식(다음 기록 전까지 그 값) → {날짜: 값}."""
    out = {}
    if not pts:
        return out
    pts = sorted(pts)
    for i, (t, v) in enumerate(pts):
        d0 = dt.date.fromisoformat(t[:10])
        d1 = dt.date.fromisoformat(pts[i + 1][0][:10]) if i + 1 < len(pts) else until
        d = d0
        while d < d1 or (d == d0 and d0 == d1):
            out[d.isoformat()] = v
            d += dt.timedelta(days=1)
            if d > until:
                break
    return out


def _fit(rows):
    """[(평균 순위, 한 달 판매)] → ln(판매) = a + b ln(순위). 점 8개 미만이거나 기울기가 이상하면 None."""
    pts = [(math.log(r), math.log(s)) for r, s in rows if r and r > 0 and s and s > 0]
    if len(pts) < 8:
        return None
    n = len(pts)
    mx, my = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    if sxx <= 0:
        return None
    b = sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx
    a = my - b * mx
    if not (-2.0 < b < -0.2):
        return None
    ss = sum((p[1] - (a + b * p[0])) ** 2 for p in pts)
    st = sum((p[1] - my) ** 2 for p in pts)
    return {"a": a, "b": b, "n": n, "r2": 1 - ss / st if st else 0}


def data():
    from .other import wm_ip
    today = dt.date.today()
    prods = {r["asin"]: dict(r) for r in q("SELECT * FROM az_prod")}
    H = {}
    for r in q("SELECT asin, kind, t, value FROM az_hist ORDER BY t"):
        H.setdefault(r["asin"], {}).setdefault(r["kind"], []).append((r["t"], r["value"]))
    start = dt.date(2024, 1, 1)
    bsr_d, cal = {}, []
    for a, h in H.items():
        dd = {d: v for d, v in _daily(h.get("bsr"), today).items() if v > 0 and d >= start.isoformat()}
        bsr_d[a] = dd
        p = prods.get(a) or {}
        last30 = [v for d, v in dd.items() if d >= (today - dt.timedelta(days=30)).isoformat()]
        if p.get("monthly_sold") and last30:
            cal.append((sum(last30) / len(last30), p["monthly_sold"]))
    fit = _fit(cal)
    months = []
    m = start
    while m <= today:
        months.append(m.strftime("%Y-%m"))
        m = (m.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    units, rev, rank_n, ratings_new, msold = {}, {}, {}, {}, {}
    per_ip, per_prod = {}, {}
    for a, dd in bsr_d.items():
        ip = wm_ip((prods.get(a) or {}).get("title"))
        price_d = _daily(H.get(a, {}).get("price"), today)
        cur_price = (prods.get(a) or {}).get("price")
        for d, r in dd.items():
            mo = d[:7]
            rank_n.setdefault(mo, set()).add(a)
            if fit:
                u = math.exp(fit["a"]) * r ** fit["b"] / 30.0
                pr = price_d.get(d) or cur_price or 0
                units[mo] = units.get(mo, 0) + u
                rev[mo] = rev.get(mo, 0) + u * (pr if pr and pr > 0 else 0)
                per_ip.setdefault(ip, {})[mo] = per_ip.setdefault(ip, {}).get(mo, 0) + u
                if d >= (today - dt.timedelta(days=30)).isoformat():
                    per_prod[a] = per_prod.get(a, 0) + u
        # 평점 수(누적) → 달마다 새로 붙은 수(달 끝 값의 차)
        mend = {}
        for d, v in sorted(_daily(H.get(a, {}).get("ratings"), today).items()):
            mend[d[:7]] = v
        prev = None
        for mo in months:
            if mo in mend:
                if prev is not None and mend[mo] >= prev:
                    ratings_new[mo] = ratings_new.get(mo, 0) + (mend[mo] - prev)
                prev = mend[mo]
        # 키파가 기록한 '지난달 N개 이상 구매'(있으면) — 달마다 마지막 값
        mlast = {}
        for d, v in sorted(_daily(H.get(a, {}).get("msold"), today).items()):
            if v > 0:
                mlast[d[:7]] = v
        for mo, v in mlast.items():
            msold[mo] = msold.get(mo, 0) + v
    top = sorted(per_prod.items(), key=lambda kv: -kv[1])[:20]
    ok, _ = _mget(f"other:{KEY}:ok")
    err, _ = _mget(f"other:{KEY}:err")
    busy, _ = _mget(f"other:{KEY}:busy")
    return {
        "months": months, "units": units, "rev": rev, "ip": per_ip, "ratings_new": ratings_new,
        "msold": msold, "ranked": {k: len(v) for k, v in rank_n.items()},
        "fit": fit, "cal_n": len(cal), "n_prod": len(prods), "n_hist": len(H),
        "top": [[a, (prods.get(a) or {}).get("title"), wm_ip((prods.get(a) or {}).get("title")), round(u),
                 (prods.get(a) or {}).get("monthly_sold"), (prods.get(a) or {}).get("price"),
                 (prods.get(a) or {}).get("bsr")] for a, u in top],
        "has_token": bool(_tok()), "busy": busy == "1",
        "updated": ok.split("|")[0] if ok else "", "status": ok, "error": err,
        "source": "https://www.amazon.com/s?k=blokees",
    }


def raw(name, asin=""):
    """받은 원자료 확인용(점검). name = keepa | discover."""
    f = RAW_DIR / f"{name}.json"
    if not f.exists():
        return {"error": "없음"}
    items = json.loads(f.read_text(encoding="utf-8"))
    if asin == "sum":   # 상품마다 이력 길이만
        def n(v):
            return len([x for x in v if isinstance(x, dict) and x.get("value") is not None]) if isinstance(v, list) else None
        return {"count": len(items), "items": [{
            "asin": i.get("asin"), "title": (i.get("title") or "")[:60], "tracking_since": i.get("tracking_since"),
            "bsr": i.get("bsr"), "monthly_sold": i.get("monthly_sold"), "rating_count": i.get("rating_count"),
            "bsr_hist": n(i.get("bsr_history")), "ranks": len(i.get("sales_ranks") or []),
            "rc_hist": n(i.get("rating_count_history") or (i.get("reviews") or {}).get("rating_count_history")),
            "keys": [k for k in i if k.endswith("history") or k in ("sales_ranks", "monthly_sold_history", "reviews")]}
            for i in items if isinstance(i, dict)]}
    if asin:
        items = [i for i in items if i.get("asin") == asin]
    else:
        items = items[:2]
    # 긴 이력은 앞뒤만
    def cut(o):
        if isinstance(o, list) and len(o) > 12:
            return o[:5] + [f"… {len(o)}개 …"] + o[-5:]
        if isinstance(o, dict):
            return {k: cut(v) for k, v in o.items()}
        return o
    return {"count": len(json.loads(f.read_text(encoding="utf-8"))), "items": [cut(i) for i in items]}
