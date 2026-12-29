"""에코틱 API: 틱톡샵 미국 공식 매장의 하루 판매량(에코틱 추정치) → 월~일 주간 판매량.

- 레일웨이 변수 ECHOTIK_USER · ECHOTIK_PASS (https://echotik.live/platform/api-keys 의 username·password). 없으면 아무것도 안 함.
- 과거는 최근 180일까지만 줌. 2026-12-29 에 2026-07-03 부터 받아 둠(echotik_day 표) → 그 뒤로는 주 1번 새 날짜만 이어 받음(1번 호출).
- 무료 호출은 48번쯤에서 끝남(402 Usage Limit Exceeded, 2026-12-29). 유료로 바꾸면 MAX_CALLS(지금까지 모두 합친 호출 상한)도 올릴 것.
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
SHOPS = {"medicube": "7495514739648989419",
         "shark_home": "7495445983518362288", "shark_beauty": "7494661364292028320", "ninja_kitchen": "7495373657684019285",
         "popmart": "7495338510115507009"}   # 팝마트는 POP MART US LOCAL SHOP(지금 대부분이 팔리는 곳). 다른 매장 POPMART US SHOP 은 30일 5,713개뿐이라 뺌(2026-12-29)
# 키워드 화면에 그릴 매장: 키워드 → [(매장, 이름)]
KW = {"sharkninja": [("shark_home", "샤크 홈"), ("ninja_kitchen", "닌자 키친"), ("shark_beauty", "샤크 뷰티")], "popmart": [("popmart", "팝마트")]}
FIRST = "2026-09-28"   # 새 매장은 여기서부터(월요일). 180일을 다 받으면 매장마다 18번이라 무료 호출이 모자람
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
        start = dt.date.fromisoformat(max(w)) + D1 if w else max(dt.date.fromisoformat(FIRST), end - D1 * 179)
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
        for kw, L in KW.items():   # 저장해 둔 화면 자료를 다시 계산(새 구역이 바로 보이게)
            if brand in [b for b, _ in L]:
                for k in q("SELECT id FROM keywords WHERE lower(name)=?", (kw,)):
                    x("INSERT OR IGNORE INTO touched VALUES(?)", (f"k:{k['id']}",))
        print("echotik", brand, f"{n}일 받음, 호출 {_val('echotik:calls')}번째", flush=True)
        return {"ok": True, "n": n}
    except Exception as e:
        _meta(f"other:echotik_{brand}:err", f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())}|{type(e).__name__}: {e}"[:300])
        print("echotik 실패", brand, str(e)[:200], flush=True)
        return {"ok": False, "error": str(e)[:200]}



def data(kw):
    shops = [{"n": n, "week": weeks(b)} for b, n in KW[kw]]
    top = max((d for s in shops for d in s["week"]), default="")
    if top:   # 받다가 만 매장(닌자 키친: 두 주만)은 선이 끊겨 안 팔린 것처럼 보임 → 석 주 넘게 뒤처지면 뺌
        cut = (dt.date.fromisoformat(top) - D1 * 21).isoformat()
        shops = [s for s in shops if s["week"] and max(s["week"]) >= cut]
    err = next((e for b, _ in KW[kw] if (e := _val(f"other:echotik_{b}:err"))), "")
    return {"shops": shops, "error": err, "updated": top}
