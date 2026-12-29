"""에코틱 API 시험: 틱톡샵 매장의 하루 판매량·판매액(최근 180일, 에코틱 추정치).

- 레일웨이 변수 ECHOTIK_USER · ECHOTIK_PASS (https://echotik.live/platform/api-keys 의 username·password). 없으면 아무것도 안 함.
- 한 쪽 10일 → 180일에 약 19번. 무료 시험 100번을 넘지 않게 모두 합쳐 MAX_CALLS 번에서 멈춤.
- 다 받으면 다시 부르지 않음. 받은 값은 echotik_day 표, 결과는 로그(ECHOTIK).
"""
import datetime as dt
import json
import os
import threading
import time

import requests

from .db import q, x

URL = "https://open.echotik.live/api/v3/echotik/seller/trend"
SHOPS = {"medicube": "7495514739648989419"}
MAX_CALLS = 60


def log(*a):
    print("ECHOTIK", *[v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in a], flush=True)


def _meta(k, v):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, v, time.time()))


def _get(params):
    k = "echotik:calls"
    n = int((q("SELECT value FROM meta WHERE key=?", (k,)) or [{"value": "0"}])[0]["value"])
    if n >= MAX_CALLS:
        raise RuntimeError(f"시험 호출 {n}번 — 한도에서 멈춤")
    _meta(k, str(n + 1))
    r = requests.get(URL, params=params, timeout=60,
                     auth=(os.environ["ECHOTIK_USER"].strip(), os.environ["ECHOTIK_PASS"].strip()))
    try:
        j = r.json()
    except Exception:
        j = {}
    if r.status_code != 200 or j.get("code") != 0:
        raise RuntimeError(f"응답 {r.status_code} code={j.get('code')} {str(j.get('message'))[:150]}")
    return j.get("data") or []


def run():
    x("""CREATE TABLE IF NOT EXISTS echotik_day(
          brand TEXT, day TEXT, sold INTEGER, gmv REAL, sold_all INTEGER, gmv_all REAL, PRIMARY KEY(brand, day))""")
    for brand, sid in SHOPS.items():
        if q("SELECT 1 FROM meta WHERE key=?", (f"echotik:done:{brand}",)):
            continue
        try:
            end = dt.datetime.utcnow().date()
            p = {"seller_id": sid, "start_date": (end - dt.timedelta(days=179)).isoformat(), "end_date": end.isoformat(), "page_size": 10}
            for page in range(1, 21):
                rows = _get({**p, "page_num": page})
                if page == 1 and rows:
                    log("첫 줄", rows[0])
                for r in rows:
                    x("INSERT OR REPLACE INTO echotik_day VALUES(?,?,?,?,?,?)",
                      (brand, r["dt"][:10], r.get("total_sale_1d_cnt"), r.get("total_sale_gmv_1d_amt"), r.get("total_sale_cnt"), r.get("total_sale_gmv_amt")))
                if len(rows) < 10:
                    break
                time.sleep(1)
            D = q("SELECT * FROM echotik_day WHERE brand=? ORDER BY day", (brand,))
            if D:
                _meta(f"echotik:done:{brand}", "1")
            log("받음", brand, f"{len(D)}일")
            for i in range(0, len(D), 10):   # 날짜, 하루 판매량, 하루 판매액, 누적 판매량
                log("값", [[r["day"], r["sold"], r["gmv"], r["sold_all"]] for r in D[i:i + 10]])
        except Exception as e:
            log("실패", brand, f"{type(e).__name__}: {e}"[:250])


def start():
    if os.environ.get("ECHOTIK_USER") and os.environ.get("ECHOTIK_PASS"):
        threading.Thread(target=run, daemon=True, name="echotik").start()
    else:
        log("키 없음")
