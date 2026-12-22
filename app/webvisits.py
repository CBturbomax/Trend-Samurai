"""사이트 월별 방문자 수(스토어퀀트, Apify 경유) — 사이트 하나에 1달러. 자동 갱신 없음, 사람이 시킬 때만 한 번.
- account(): Apify 요금제·이번 달 사용액·한도(무료 호출, 돈 안 듦).
- buy(domain): 무료 크레딧이 1달러 넘게 남았을 때만 돌림. 받은 응답은 /data/apify/ 에 남겨 같은 달에 두 번 사지 않음.
"""
import datetime as dt
import json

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


def buy(domain):
    old = saved(domain)
    if old:
        return {"reused": True, **old}
    a = account()
    credit, used = a.get("plan", {}).get("monthlyUsageCreditsUsd"), a.get("used")
    if a.get("plan", {}).get("monthlyBasePriceUsd") != 0 or credit is None or used is None or credit - used < PRICE:
        return {"error": "무료 크레딧 확인 안 됨 또는 1달러 미만 — 안 돌림", "account": a}
    items, status, usd = A._run(ACTOR, {"domains": [domain], "similarSites": 0, "includeDemographics": False}, max_usd=PRICE, wait_s=600)
    r = {"domain": domain, "at": A._now(), "status": status, "usd": usd, "items": items}
    A.RAW_DIR.mkdir(parents=True, exist_ok=True)
    _file(domain).write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    return r
