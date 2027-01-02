"""모니드 유료 도구 시험(2027-01-02 사용자 승인: 시계열 시험에 모두 합쳐 0.70달러까지).

- 여기 적힌 도구(ALLOW)만, 한 번에 적힌 값까지만(maxCost). 쓴 돈을 적어 두고 합계가 CAP 을 넘을 호출은 안 함.
- 같은 호출은 받은 답을 다시 씀(두 번 사지 않음). 화면·주소로는 부를 수 없고 JOBS 에 적은 것만 서버가 한 번 부름.
"""
import hashlib
import json
import threading
import time

import requests

from . import monid as M

CAP = 0.70
ALLOW = {"/ai/mentions-historical": ("dataforseo", 0.13), "/sponsors/search": ("podscan", 0.006), "/sponsors/trend": ("podscan", 0.006),
         "/demand/trends": ("jinko", 0.006), "/demand/destination-trends": ("jinko", 0.006)}


def _log(*a):
    print("monid유료", *a, flush=True)


def spent():
    return sum(c["cost"] for c in M.get("mpaid:ledger", []))


def buy(ep, inp):
    """유료 호출 하나. 이미 받은 답이 있으면 그걸 돌려줌."""
    prov, top = ALLOW[ep]
    k = hashlib.sha1(json.dumps([ep, inp], sort_keys=True).encode()).hexdigest()[:16]
    old = M.get(f"mpaid:r:{k}")
    if old is not None:
        return old
    led = M.get("mpaid:ledger", [])
    if any(c["k"] == k for c in led):
        raise M.MonidError("이미 한 번 부른 호출(답을 못 받음) — 다시 사지 않음")
    if spent() + top > CAP:
        raise M.MonidError(f"예산 {CAP}달러를 넘게 됨(지금까지 {spent():.3f})")
    M.put("mpaid:ledger", led + [{"k": k, "ep": ep, "inp": inp, "cost": top, "t": time.time()}])   # 먼저 최대값으로 적고, 답이 오면 실제 값으로
    r = requests.post(M.BASE + "/v1/run", headers={**M._h(), "Prefer": "wait=60", "Idempotency-Key": "ts-" + k}, timeout=100,
                      json={"provider": prov, "endpoint": ep, "input": inp, "maxCost": top, "tag": "trend-samurai-paid"})
    if r.status_code not in (200, 202):
        _set(k, 0, f"{r.status_code} {r.text[:200]}")
        raise M.MonidError(f"{r.status_code} {r.text[:300]}")
    j = r.json()
    for _ in range(20):
        if j.get("status") not in ("READY", "RUNNING", "STOPPING"):
            break
        time.sleep(5)
        g = requests.get(f"{M.BASE}/v1/runs/{j['runId']}", headers={**M._h(), "Prefer": "wait=20"}, timeout=60)
        if g.status_code == 200:
            j = g.json()
    c = (j.get("cost") or {}).get("value")
    ok = j.get("status") == "COMPLETED" and j.get("outcome") != "FAILED"
    _set(k, c if c is not None else top, None if ok else f"{j.get('status')}/{j.get('outcome')}")
    _log("샀음", ep, json.dumps(inp, ensure_ascii=False)[:120], c, j.get("status"), j.get("outcome"))
    if not ok:
        raise M.MonidError(f"{j.get('status')}/{j.get('outcome')} {json.dumps(j.get('providerResponse'))[:200]}")
    M.put(f"mpaid:r:{k}", j.get("output"))
    return j.get("output")


def _set(k, cost, err):
    M.put("mpaid:ledger", [{**c, "cost": cost, "err": err} if c["k"] == k else c for c in M.get("mpaid:ledger", [])])


BRANDS = {"메디큐브": "medicube", "아누아": "anua", "바이오던스": "biodance", "로드": "rhode skin", "세라비": "cerave"}
ADS = {"힘스": "Hims", "집리크루터": "ZipRecruiter", "인디드": "Indeed", "베터헬프": "BetterHelp", "쇼피파이": "Shopify"}


def jobs():
    res = M.get("mpaid:out", {})

    def do(name, f):
        if name in res and "err" not in res[name]:
            return res[name]["v"]
        try:
            res[name] = {"v": f()}
        except Exception as e:
            res[name] = {"err": f"{type(e).__name__}: {e}"[:300]}
        M.put("mpaid:out", res)
        return res[name].get("v")
    do("항공 서울행 주별", lambda: buy("/demand/trends", {"queryParams": {"origins": "Country:JP,Country:CN,Country:TW,Country:US,Country:TH", "destinations": "Country:KR", "granularity": "week", "trend_window": 52}}))
    for n, w in ADS.items():
        s = do(f"광고주 {n}", lambda: buy("/sponsors/search", {"queryParams": {"query": w, "per_page": 10}}))
        rows = (s or {}).get("sponsors") or []
        hit = [r for r in rows if (r.get("name") or "").strip().lower().startswith(w.lower())] or rows[:1]
        if hit:
            b = max(hit, key=lambda r: r.get("sponsors_count") or 0)
            do(f"광고 {n}", lambda: {"who": b.get("name"), "url": b.get("url"), "d": buy("/sponsors/trend", {"pathParams": {"sponsor_id": b["api_id"]}, "queryParams": {"period": "12m"}})})
    for n, w in BRANDS.items():
        v = do(f"AI {n}", lambda: buy("/ai/mentions-historical", {"body": {"target": [{"keyword": w, "search_scope": ["answer"]}], "platform": "chat_gpt", "location_code": 2840, "language_code": "en", "date_from": "2025-08-01"}}))
        if not v or '"mentions"' not in json.dumps(v):   # 첫 브랜드에서 값이 안 나오면 나머지는 사지 않음
            _log("AI 언급 값 없음 — 멈춤", str(res.get(f"AI {n}"))[:300])
            break
    _log("끝. 쓴 돈", round(spent(), 4))


def state():
    return {"spent": round(spent(), 4), "out": M.get("mpaid:out", {})}


def start():
    if M.key():
        threading.Thread(target=jobs, daemon=True, name="monidpaid").start()
