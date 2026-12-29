"""에코틱 API: 틱톡샵 미국 공식 매장의 하루 판매량(에코틱 추정치) → 월~일 주간 판매량.

- 레일웨이 변수 ECHOTIK_USER · ECHOTIK_PASS (https://echotik.live/platform/api-keys 의 username·password). 없으면 아무것도 안 함.
- 과거는 최근 180일까지만 줌. 2026-12-29 에 2026-07-03 부터 받아 둠(echotik_day 표) → 그 뒤로는 주 1번 새 날짜만 이어 받음(1번 호출).
- 무료 시험은 100번 → 모두 합쳐 MAX_CALLS 번에서 멈춤.
- 판매액(gmv)은 화면에 쓰지 않음: 개당 40~180달러로 흔들림(2026-12-29 확인. 틱톡샵 상품 값 자체가 틀리게 오는 것이 있음).
- 하루 0개·다음 날 두 배처럼 하루씩 밀린 날이 있음(8/8·8/9) → 하루 값은 보여 주지 않고 7일이 다 찬 주만 더함.
- 하루 판매량의 합과 누적 판매량의 차이는 대개 맞지만 11월 중순 두 주는 누적이 27~35% 더 늘었음 → 작은 쪽인 하루 판매량을 씀.
"""
import datetime as dt
import os
import time

import requests

from .db import q, x

URL = "https://open.echotik.live/api/v3/echotik/seller/trend"
SHOPS = {"medicube": "7495514739648989419"}
MAX_CALLS = 95
D1 = dt.timedelta(days=1)


def init():
    x("""CREATE TABLE IF NOT EXISTS echotik_day(
          brand TEXT, day TEXT, sold INTEGER, gmv REAL, sold_all INTEGER, gmv_all REAL, PRIMARY KEY(brand, day))""")


def _val(k, d=""):
    return (q("SELECT value FROM meta WHERE key=?", (k,)) or [{"value": d}])[0]["value"]


def _meta(k, v):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, v, time.time()))


def _get(params, url=URL):
    n = int(_val("echotik:calls", "0"))
    if n >= MAX_CALLS:
        raise RuntimeError(f"무료 호출 {n}번을 다 씀")
    _meta("echotik:calls", str(n + 1))
    r = requests.get(url, params=params, timeout=60,
                     auth=(os.environ["ECHOTIK_USER"].strip(), os.environ["ECHOTIK_PASS"].strip()))
    try:
        j = r.json()
    except Exception:
        j = {}
    if r.status_code != 200 or j.get("code") != 0:
        raise RuntimeError(f"응답 {r.status_code} code={j.get('code')} {str(j.get('message'))[:150]}")
    return j.get("data") or []


def weeks(brand):
    """{일요일: 월~일 판매량}. 7일이 다 있는 주만."""
    D = {r["day"]: r["sold"] for r in q("SELECT day, sold FROM echotik_day WHERE brand=? AND sold IS NOT NULL", (brand,))}
    out = {}
    for d in sorted(D):
        e = dt.date.fromisoformat(d)
        if e.weekday() == 6:
            w = [D.get((e - D1 * i).isoformat()) for i in range(7)]
            if None not in w:
                out[d] = sum(w)
    return out


def due(brand):
    """다음 일요일 값이 나왔을 때(이틀 늦게 올라옴)만. 아직 없으면 하루 뒤 다시."""
    if not (os.environ.get("ECHOTIK_USER") and os.environ.get("ECHOTIK_PASS")):
        return False
    w = weeks(brand)
    if w and dt.datetime.utcnow().date() < dt.date.fromisoformat(max(w)) + D1 * 9:
        return False
    t = q("SELECT updated_at FROM meta WHERE key=?", (f"other:echotik_{brand}:try",))
    return not t or time.time() - t[0]["updated_at"] > 23 * 3600


def refresh(brand):
    try:
        end = dt.datetime.utcnow().date()
        w = weeks(brand)
        start = dt.date.fromisoformat(max(w)) + D1 if w else end - D1 * 179
        n = 0
        for page in range(1, 21):
            rows = _get({"seller_id": SHOPS[brand], "start_date": start.isoformat(), "end_date": end.isoformat(),
                         "page_num": page, "page_size": 10})
            for r in rows:
                x("INSERT OR REPLACE INTO echotik_day VALUES(?,?,?,?,?,?)",
                  (brand, r["dt"][:10], r.get("total_sale_1d_cnt"), r.get("total_sale_gmv_1d_amt"), r.get("total_sale_cnt"), r.get("total_sale_gmv_amt")))
            n += len(rows)
            if len(rows) < 10:
                break
            time.sleep(1)
        _meta(f"other:echotik_{brand}:err", "")
        print("echotik", brand, f"{n}일 받음, 호출 {_val('echotik:calls')}번째", flush=True)
        return {"ok": True, "n": n}
    except Exception as e:
        _meta(f"other:echotik_{brand}:err", f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())}|{type(e).__name__}: {e}"[:300])
        print("echotik 실패", brand, str(e)[:200], flush=True)
        return {"ok": False, "error": str(e)[:200]}


FIND = ["Shark", "Ninja Kitchen", "POP MART", "POPMART", "roborock", "UGREEN", "Anker", "HEYDUDE", "Crocs", "Melaxin"]


def find():
    """매장 번호 찾기: 이름마다 1번 호출, 판매량 많은 순. 결과는 로그(echotik 찾기). 한 번 찾은 이름은 다시 안 부름."""
    if not (os.environ.get("ECHOTIK_USER") and os.environ.get("ECHOTIK_PASS")):
        return
    for w in FIND:
        if _val(f"echotik:find:{w}"):
            continue
        try:
            rows = _get({"keyword": w, "region": "US", "seller_sort_field": 1, "sort_type": 1, "page_num": 1, "page_size": 10},
                        URL.replace("/trend", "/list"))
            _meta(f"echotik:find:{w}", "1")
            for r in rows[:6]:
                print("echotik 찾기", w, "|", r.get("seller_name"), "|", r.get("seller_id"), "| 30일", r.get("total_sale_30d_cnt"), "| 90일", r.get("total_sale_90d_cnt"),
                      "| 누적", r.get("total_sale_cnt"), "| 30일 판매액", r.get("total_sale_gmv_30d_amt"), "| 상품", r.get("total_crawl_product_cnt"), flush=True)
            if not rows:
                print("echotik 찾기", w, "| 없음", flush=True)
        except Exception as e:
            print("echotik 찾기 실패", w, str(e)[:200], flush=True)
            return
        time.sleep(1)
