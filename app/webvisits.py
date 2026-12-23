"""사이트 월별 방문자 수(스토어퀀트, Apify 경유) — 사이트 하나에 1달러. 자동 갱신 없음, 사람이 시킬 때만 한 번.
- account(): Apify 요금제·이번 달 사용액·한도(무료 호출, 돈 안 듦).
- once(domain): 무료 크레딧이 1달러 넘게 남았을 때 한 번만 돌림(실행당 최대 1달러). 응답은 /data/apify/ 에 남김.
"""
import datetime as dt
import json
import time

import requests

from . import amazon as A

ACTOR = "storequant~website-traffic-history"
PRICE = 1.0


def account():
    if not A._tok():
        return {"error": "APIFY_TOKEN 없음"}
    out = {}
    me = requests.get(f"{A.API}/users/me", headers=A._h(), timeout=30)
    lim = requests.get(f"{A.API}/users/me/limits", headers=A._h(), timeout=30)
    out["http"] = [me.status_code, lim.status_code]
    p = ((me.json().get("data") or {}).get("plan") or {}) if me.ok else {}
    out["plan"] = {k: p.get(k) for k in ("id", "description", "isEnabled", "monthlyBasePriceUsd", "monthlyUsageCreditsUsd", "maxMonthlyUsageUsd")}
    d = (lim.json().get("data") or {}) if lim.ok else {}
    out["cycle"] = d.get("monthlyUsageCycle")
    out["used"] = (d.get("current") or {}).get("monthlyUsageUsd")
    out["max"] = (d.get("limits") or {}).get("maxMonthlyUsageUsd")
    return out


def _file(domain):
    return A.RAW_DIR / f"visits_{domain}_{dt.datetime.utcnow():%Y-%m}.json"


def saved(domain):
    f = _file(domain)
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def once(domain):
    """딱 한 번만 삼(사용자가 시킨 것). 표시 파일을 먼저 만들고 실행 번호를 적어 두어, 재시작해도 새로 사지 않고 이어서 결과만 받음."""
    if saved(domain):
        return
    A.RAW_DIR.mkdir(parents=True, exist_ok=True)
    mark = A.RAW_DIR / f"visits_{domain}.once.json"
    put = lambda d: mark.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    try:
        with open(mark, "x", encoding="utf-8") as f:
            f.write("{}")
        st = {}
    except FileExistsError:
        st = json.loads(mark.read_text(encoding="utf-8") or "{}")
        if not st.get("run"):   # 실행 번호가 없으면 샀는지 알 수 없으니 다시 사지 않음
            return
    try:
        if not st.get("run"):
            a = account()
            pl, used = a.get("plan") or {}, a.get("used")
            credit = pl.get("monthlyUsageCreditsUsd")
            if pl.get("monthlyBasePriceUsd") != 0 or credit is None or used is None or credit - used < PRICE:
                put({"at": A._now(), "error": "무료 크레딧 확인 안 됨 또는 1달러 미만 — 안 돌림", "account": a})
                return
            r = requests.post(f"{A.API}/acts/{ACTOR}/runs", headers=A._h(), timeout=60, params={"maxTotalChargeUsd": PRICE},
                              json={"domains": [domain], "similarSites": 0, "includeDemographics": False})
            if r.status_code >= 400:
                put({"at": A._now(), "error": f"실행 거절 {r.status_code}: {r.text[:300]}"})
                return
            st = {"at": A._now(), "run": r.json()["data"]["id"], "used_before": used}
            put(st)
        for _ in range(60):
            d = requests.get(f"{A.API}/actor-runs/{st['run']}", headers=A._h(), timeout=30).json()["data"]
            if d["status"] in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
                break
            time.sleep(10)
        else:
            put({**st, "error": "10분 안에 안 끝남"})
            return
        items = requests.get(f"{A.API}/datasets/{d['defaultDatasetId']}/items", headers=A._h(), timeout=60, params={"format": "json"}).json()
        res = {"domain": domain, "at": A._now(), "status": d["status"], "message": d.get("statusMessage"), "usd": d.get("usageTotalUsd"),
               "events": d.get("chargedEventCounts"), "used_before": st.get("used_before"), "items": items}
        _file(domain).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        put({**st, "error": f"{type(e).__name__}: {str(e)[:200]}"})


def state(domain):
    mark = A.RAW_DIR / f"visits_{domain}.once.json"
    return {"saved": saved(domain), "mark": json.loads(mark.read_text(encoding="utf-8") or "{}") if mark.exists() else None}
