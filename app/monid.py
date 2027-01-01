"""모니드(monid.ai) 무료 소셜 API — 레딧·틱톡·유튜브 글과 댓글. 키는 Railway 변수 MONID_API_KEY.

돈이 나가지 않게 세 겹으로 막음(2027-01-02 사용자 지정: 무료만):
1. 모니드 목록에서 'free' 꼬리표가 붙고 가격이 0인 도구만 부름(FREE). 그 밖의 이름은 이 파일이 거절
2. 요청마다 maxCost=0 → 0보다 비싸면 모니드가 거절(MAX_COST_EXCEEDED)
3. 응답의 cost 가 0이 아니면 그 자리에서 전부 멈춤(monid:stop)
무료 몫은 계정마다 시간당 50건·하루 200건(UTC 자정에 다시 참). 여유를 두고 그보다 적게 씀.
"""
import datetime as dt
import json
import os
import threading
import time

import requests

from .db import q, x

BASE = "https://api.monid.ai"
HOUR_MAX, DAY_MAX = 40, 170
_L = threading.Lock()


class MonidError(Exception):
    pass


class Quota(MonidError):
    pass


def key():
    return (os.environ.get("MONID_API_KEY") or "").strip()


def get(k, default=None):
    r = q("SELECT value FROM meta WHERE key=?", (k,))
    return json.loads(r[0]["value"]) if r else default


def put(k, v):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, json.dumps(v, ensure_ascii=False), time.time()))


def _h():
    return {"Authorization": "Bearer " + key(), "Content-Type": "application/json"}


def _zero(price):
    """가격표 어디에도 0보다 큰 금액이 없나."""
    if isinstance(price, dict):
        return all(not (k == "value" and isinstance(v, (int, float)) and v > 0) and _zero(v) for k, v in price.items())
    if isinstance(price, list):
        return all(_zero(v) for v in price)
    return True


def catalog():
    """지금 무료인 도구 전부 → {경로: 제공자}. 이 조회는 키도 몫도 안 씀."""
    out, cur = {}, None
    for _ in range(20):
        r = requests.get(BASE + "/public/v1/endpoints", params={"tags": "free", "limit": 100, **({"cursor": cur} if cur else {})}, timeout=40)
        r.raise_for_status()
        j = r.json()
        for e in j["items"]:
            if "free" in e["tags"] and _zero(e["price"]):
                out[e["endpoint"]] = {"provider": e["provider"], "name": e["displayName"], "limits": (e.get("offer") or {}).get("limits")}
        cur = j.get("cursor")
        if not cur:
            break
    put("monid:free", out)
    return out


def inspect(ep):
    e = get("monid:free", {})[ep]
    r = requests.post(BASE + "/v1/inspect", headers=_h(), json={"provider": e["provider"], "endpoint": ep}, timeout=40)
    if r.status_code != 200:
        raise MonidError(f"inspect {r.status_code} {r.text[:200]}")
    return r.json()


def used():
    now = time.time()
    a = [t for t in get("monid:calls", []) if t > now - 86400]
    day0 = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return a, sum(t > now - 3600 for t in a), sum(t >= day0 for t in a)


def run(ep, inp, wait=60):
    """무료 도구 하나를 부름 → output. inp = {"body"|"queryParams"|"pathParams": {...}}"""
    e = (get("monid:free") or {}).get(ep)
    if not key():
        raise MonidError("MONID_API_KEY 없음")
    if get("monid:stop"):
        raise MonidError("비용이 찍혀 멈춤: " + str(get("monid:stop")))
    if not e:
        raise MonidError(f"무료 목록에 없는 도구: {ep}")
    with _L:   # 부르기 전에 셈(실패해도 몫이 깎일 수 있음)
        a, h, d = used()
        if h >= HOUR_MAX or d >= DAY_MAX:
            raise Quota(f"무료 몫 아끼는 중(1시간 {h}건·오늘 {d}건)")
        put("monid:calls", a + [time.time()])
    r = requests.post(BASE + "/v1/run", headers={**_h(), "Prefer": f"wait={wait}"}, timeout=wait + 40,
                      json={"provider": e["provider"], "endpoint": ep, "input": inp, "maxCost": 0, "tag": "trend-samurai"})
    if r.status_code == 429:
        raise Quota("429 " + r.text[:200])
    if r.status_code not in (200, 202):
        raise MonidError(f"{r.status_code} {r.text[:300]}")
    j = r.json()
    for _ in range(12):
        if j.get("status") not in ("READY", "RUNNING", "STOPPING"):
            break
        time.sleep(5)
        g = requests.get(f"{BASE}/v1/runs/{j['runId']}", headers={**_h(), "Prefer": "wait=20"}, timeout=60)
        if g.status_code == 200:
            j = g.json()
    if ((j.get("cost") or {}).get("value") or 0) > 0:
        put("monid:stop", {"endpoint": ep, "cost": j["cost"]})
    if j.get("status") != "COMPLETED" or j.get("outcome") == "FAILED":
        raise MonidError(f"{j.get('status')}/{j.get('outcome')} {json.dumps(j.get('providerResponse'))[:200]} {j.get('reason') or ''}")
    return j.get("output")


def probe():
    """처음 한 번: 무료 목록·입력 형식을 받아 적어 둠(실행은 안 함)."""
    out = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "key": bool(key()), "spec": {}}
    try:
        for ep in catalog():
            if any(s in ep.lower() for s in ("reddit", "tiktok", "youtube", "instagram", "linkedin", "twitter", "/x/")):
                try:
                    i = inspect(ep)
                    out["spec"][ep] = {"input": i.get("input"), "price": i.get("price"), "notes": i.get("notes")}
                except Exception as e:
                    out["spec"][ep] = {"err": str(e)[:300]}
                time.sleep(.5)
    except Exception as e:
        out["err"] = f"{type(e).__name__}: {e}"[:300]
    put("monid:probe", out)


def loc(ep, args):
    """입력을 도구가 바라는 자리(body·queryParams·pathParams)에 넣음. 모르는 칸은 뺌."""
    spec = (((get("monid:probe") or {}).get("spec") or {}).get(ep) or {}).get("input") or {}
    out = {}
    for part in ("body", "queryParams", "pathParams"):
        props = (spec.get(part) or {}).get("properties") or {}
        got = {k: v for k, v in args.items() if k in props}
        if got:
            out[part] = got
    return out


def sample():
    """응답 모양을 한 번만 받아 봄(3건)."""
    if get("monid:sample"):
        return
    out = {}
    for name, ep, args in (("reddit", "/free/reddit/search", {"query": "medicube", "sort": "top", "postedWithin": "this-month", "limit": 3}),
                           ("tiktok", "/free/tiktok/search", {"query": "medicube", "sortBy": "most-liked", "postedWithin": "this-month", "limit": 3}),
                           ("instagram", "/free/instagram/posts", {"handle": "medicube_global_official", "limit": 3})):
        t = time.time()
        try:
            out[name] = {"inp": loc(ep, args), "sec": None, "out": run(ep, loc(ep, args))}
        except Exception as e:
            out[name] = {"inp": loc(ep, args), "err": f"{type(e).__name__}: {e}"[:400]}
        out[name]["sec"] = round(time.time() - t, 1)
    put("monid:sample", out)


def shape(v, d=0):
    """응답의 칸 이름과 값 앞부분만(점검용)."""
    if isinstance(v, dict):
        return {k: shape(w, d + 1) for k, w in v.items()}
    if isinstance(v, list):
        return [shape(w, d + 1) for w in v[:2]] + ([f"…{len(v)}개"] if len(v) > 2 else [])
    return v[:70] if isinstance(v, str) else v


def status():
    _, h, d = used()
    return {"key": bool(key()), "hour": h, "day": d, "stop": get("monid:stop"), "free": get("monid:free", {}), "n_spec": len((get("monid:probe") or {}).get("spec") or {})}


def start():
    if key():
        threading.Thread(target=lambda: (probe(), sample()), daemon=True, name="monid").start()
