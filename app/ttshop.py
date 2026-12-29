"""틱톡샵 미국 공식 매장의 상품별 누적 판매 개수(DataXAPI, 쪽당 0.002달러).

- 틱톡샵은 상품마다 '지금까지 몇 개 팔렸나'만 보여 줌(과거 이력 없음) → 매주 월요일(세계시) 매장 전 상품을 적어 두고, 지난번과의 차이로 주간 판매량을 냄(이름표는 그 앞 일요일).
- 2026-12-27 까지의 매장 전체 주간 판매량은 에코틱 추정치(app/echotik.py), 그 뒤는 여기서 낸 값을 이어 붙임.
- 첫 기록은 시험 호출 때 받아 둔 응답(/data/dataxapi/shop_*.json)에서 읽음(추가 비용 없음).
- 가격은 적지 않음: 상품 값이 9,878달러로 오는 등 믿을 수 없음(2026-12-29 확인). 그래서 매출도 계산하지 않음.
- 비용: 메디큐브 한 번에 8쪽 = 0.016달러. 한 달 호출 수 상한은 dataxapi.SHOP_CALLS.
"""
import datetime as dt
import time

from . import dataxapi as dx
from . import echotik
from .db import q, x

SHOPS = {"medicube": "7495514739648989419",   # 이름: 매장 번호
         "shark_home": "7495445983518362288", "shark_beauty": "7494661364292028320", "ninja_kitchen": "7495373657684019285"}
# 매장 전체 주간 판매량만 보여 주는 키워드: 키워드 → [(매장, 이름)]
KW = {"sharkninja": [("shark_home", "샤크 홈"), ("ninja_kitchen", "닌자 키친"), ("shark_beauty", "샤크 뷰티")]}
PATH = "/v1/tiktok/shop/sellers/products/list"


def _meta(key, value):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, value, time.time()))


def init():
    x("""CREATE TABLE IF NOT EXISTS ttshop(
          brand TEXT, day TEXT, pid TEXT, title TEXT, sold INTEGER, reviews INTEGER,
          PRIMARY KEY(brand, day, pid))""")
    try:
        _import_saved()
    except Exception as e:
        print("ttshop 첫 기록 실패", e, flush=True)


def _rows(items):
    out = {}
    for i in items:
        m = i.get("metrics") or {}
        if i.get("id") and isinstance(m.get("sold"), int):
            out[str(i["id"])] = (i.get("title") or "", m["sold"], m.get("reviews"))
    return out


def _save(brand, day, rows):
    x("BEGIN")
    for pid, (t, s, r) in rows.items():
        x("INSERT OR REPLACE INTO ttshop VALUES(?,?,?,?,?,?)", (brand, day, pid, t, s, r))
    x("COMMIT")


def _import_saved():
    """기록이 하나도 없을 때만: 받아 둔 매장 응답을 첫 기록으로. 마지막 쪽까지 있는 것만 씀."""
    for brand, sid in SHOPS.items():
        if q("SELECT 1 FROM ttshop WHERE brand=? LIMIT 1", (brand,)):
            continue
        items, day, done = [], None, False
        for n in dx.saved():
            if not n.startswith("shop_"):
                continue
            d = dx.load(n)
            rq, rs = d.get("req") or {}, d.get("resp") or {}
            if d.get("http") != 200 or rq.get("path") != PATH or (rq.get("params") or {}).get("id") != sid:
                continue
            items += (rs.get("data") or {}).get("items") or []
            day = day or ((rs.get("meta") or {}).get("fetched_at") or "")[:10]
            if not (rs.get("page") or {}).get("has_more"):
                done = True
                break
        if done and day:
            _save(brand, day, _rows(items))
            print("ttshop 첫 기록", brand, day, len(_rows(items)), flush=True)
            for k in q("SELECT id FROM keywords WHERE lower(name)=?", (brand,)):   # 저장해 둔 화면 자료를 다시 계산(새 구역이 바로 보이게)
                x("INSERT OR IGNORE INTO touched VALUES(?)", (f"k:{k['id']}",))


def _next(last):
    """지난 기록 다음의 월요일."""
    d = dt.date.fromisoformat(last)
    return d + dt.timedelta(days=7 - d.weekday())


def due(brand):
    last = q("SELECT MAX(day) AS d FROM ttshop WHERE brand=?", (brand,))[0]["d"]
    if last and dt.datetime.utcnow().date() < _next(last):
        return False
    t = q("SELECT updated_at FROM meta WHERE key=?", (f"other:ttshop_{brand}:try",))
    return not t or time.time() - t[0]["updated_at"] > 23 * 3600   # 실패하면 하루 뒤 다시


def refresh(brand):
    """매장 전 상품을 한 번 적음. 다음 월요일 전이면 돈을 쓰지 않고 그만둠."""
    last = q("SELECT MAX(day) AS d FROM ttshop WHERE brand=?", (brand,))[0]["d"]
    today = dt.datetime.utcnow().date()
    if last and today < _next(last):
        return {"ok": True, "skip": last}
    try:
        items, cur, done = [], None, False
        for _ in range(20):
            p = {"id": SHOPS[brand], **({"cursor": cur} if cur else {})}
            _, code, j = dx.shop("GET", PATH, p, reuse=False)
            if code == 402:   # 잔액 없음: 충전하지 않기로 함(사용자 결정 2026-12-29) → 실패로 띄우지 않고 받아 둔 데까지만 보임
                _meta(f"other:ttshop_{brand}:err", "")
                print("ttshop 잔액 없음", brand, flush=True)
                return {"ok": False, "error": "잔액 없음"}
            if code != 200:
                raise RuntimeError(f"{code} {str(j)[:150]}")
            items += (j.get("data") or {}).get("items") or []
            pg = j.get("page") or {}
            cur = pg.get("next_cursor")
            if not pg.get("has_more") or not cur:
                done = True
                break
        rows = _rows(items)
        prev = q("SELECT COUNT(*) AS n FROM ttshop WHERE brand=? AND day=?", (brand, last))[0]["n"] if last else 0
        if not done or not rows or len(rows) < prev * .7:   # 일부만 온 것을 그대로 적으면 판매량이 적게 나옴
            raise RuntimeError(f"상품이 덜 왔음({len(rows)}개, 지난번 {prev}개)")
        _save(brand, today.isoformat(), rows)
        _meta(f"other:ttshop_{brand}:err", "")
        print("ttshop", brand, today, f"상품 {len(rows)}개, 누적 {sum(r[1] for r in rows.values())}개", flush=True)
        return {"ok": True, "n": len(rows)}
    except Exception as e:
        _meta(f"other:ttshop_{brand}:err", f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())}|{type(e).__name__}: {e}"[:300])
        print("ttshop 실패", brand, str(e)[:200], flush=True)
        return {"ok": False, "error": str(e)[:200]}


def _err(brand):
    return (q("SELECT value FROM meta WHERE key=?", (f"other:ttshop_{brand}:err",)) or [{"value": ""}])[0]["value"]


def _weeks(days):
    """{일요일: {상품: 7일 판매량}}. 두 기록에 다 있는 상품의 차이. 줄어든 값(틱톡이 고친 것)은 0. 7일이 아닌 구간은 7일 값으로 고침."""
    ds, out = sorted(days), {}
    for a, b in zip(ds, ds[1:]):
        B = dt.date.fromisoformat(b)
        k = 7 / (B - dt.date.fromisoformat(a)).days
        out[(B - dt.timedelta(days=B.weekday() + 1)).isoformat()] = {p: round(max(0, v - days[a][p]) * k) for p, v in days[b].items() if p in days[a]}
    return out


def _days(brand):
    prod, days = {}, {}
    for r in q("SELECT day, pid, title, sold FROM ttshop WHERE brand=? ORDER BY day", (brand,)):
        prod[r["pid"]] = r["title"]
        days.setdefault(r["day"], {})[r["pid"]] = r["sold"]
    return prod, days


def hist(brand, week):
    """매장 전체 주간 판매량: 에코틱 과거 + 그 뒤 우리가 적은 값."""
    old = echotik.weeks(brand)
    return {**old, **{d: sum(v.values()) for d, v in week.items() if d > echotik.LAST}}


def data(brand):
    prod, days = _days(brand)
    ds, week = sorted(days), _weeks(days)
    h = hist(brand, week)
    return {"titles": prod, "days": ds, "last": days[ds[-1]] if ds else {}, "week": week, "hist": h, "next": _next(ds[-1]).isoformat() if ds else "",
            "updated": ds[-1] if ds else "", "error": _err(brand), "source": "https://www.tiktok.com/shop"}


def shops(kw):
    S = [{"n": n, "week": hist(b, _weeks(_days(b)[1]))} for b, n in KW[kw]]
    return {"shops": [z for z in S if z["week"]], "error": next((e for b, _ in KW[kw] if (e := _err(b))), ""),
            "updated": max((d for z in S for d in z["week"]), default="")}
