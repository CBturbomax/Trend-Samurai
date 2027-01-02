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


COL = {"메디큐브": "#FFCB05", "아누아": "#70C1B3", "바이오던스": "#B39DDB", "로드": "#5B9BD5", "세라비": "#E6ECF1",
       "힘스": "#70C1B3", "집리크루터": "#FFCB05", "인디드": "#5B9BD5", "베터헬프": "#B39DDB", "쇼피파이": "#E6ECF1"}


def charts():
    """화면용: 차트 네 개의 값. 이번 달(덜 찬 달)과 모든 브랜드가 0인 달(자료 회사가 못 모은 달)은 비움."""
    import datetime as dt
    from . import joint
    out, now = M.get("mpaid:out", {}), dt.date.today().strftime("%Y-%m")
    ai = {}
    for n in BRANDS:
        v = (out.get(f"AI {n}") or {}).get("v")
        rows = []

        def walk(o):
            if isinstance(o, dict):
                if "year" in o and "month" in o and "metrics" in o:
                    rows.append((f"{o['year']}-{int(o['month']):02d}", (o["metrics"] or {}).get("mentions") or 0))
                else:
                    [walk(w) for w in o.values()]
            elif isinstance(o, list):
                [walk(w) for w in o]
        walk(v)
        ai[n] = {m: c for m, c in rows if m < now}
    ms = sorted({m for a in ai.values() for m in a if any(b.get(m) for b in ai.values())})
    ai = {n: {m: a.get(m, 0) for m in ms} for n, a in ai.items()}
    ads = {}
    for n in ADS:
        d = ((out.get(f"광고 {n}") or {}).get("v") or {}).get("d")
        pts = {}

        def pick(o):
            if isinstance(o, dict):
                if "label" in o and "episode_count" in o:
                    m = dt.datetime.strptime(o["label"], "%b %Y").strftime("%Y-%m")
                    if m < now:
                        pts[m] = o["episode_count"]
                else:
                    [pick(w) for w in o.values()]
            elif isinstance(o, list):
                [pick(w) for w in o]
        pick(d)
        ads[n] = pts
    en = {"메디큐브": "medicube", "아누아": "anua", "바이오던스": "biodance", "로드": "rhode", "세라비": "cerave"}
    js = joint.get(list(en.values()), "US", ask=False)["series"]
    g = {}
    for n, k in en.items():
        by = {}
        for w, v in (js.get(k) or {}).items():
            by.setdefault(w[:7], []).append(v)
        g[n] = {m: sum(v) / len(v) for m, v in by.items() if ms and ms[0] <= m < now}
    rel = lambda d: {n: {m: round(v / d["세라비"][m] * 100, 2) for m, v in s.items() if d.get("세라비", {}).get(m)} for n, s in d.items() if n != "세라비"}
    return [{"t": "챗지피티 답변 속 언급 · 세라비 100번당", "u": "(단위: 번)", "s": rel(ai), "src": "데이터포SEO"},
            {"t": "구글 검색량 · 세라비를 100으로", "u": "(단위: 지수)", "s": rel(g), "src": "구글 트렌드"},
            {"t": "챗지피티 답변 속 언급 횟수", "u": "(단위: 번)", "s": ai, "src": "데이터포SEO"},
            {"t": "팟캐스트 광고가 붙은 에피소드 수", "u": "(단위: 편)", "s": ads, "src": "팟스캔"}]


def page(data=None):
    import re
    from . import insta
    h = insta.page(None)
    h = h.replace("k>4?680:k>1?470:420", "k>1?470:420")
    a, b = h.index("let IG=null;"), h.index("addEventListener('resize',()=>render());")
    lab = h[h.index("/* 숫자: 달마다"):h.index("if(IG)render();else")]
    lab = lab.replace("['ig-v','ig-a','ig-n']", "CS.map((c,i)=>'c'+i)")
    js = """
let CS=__DATA__;const COL=__COL__;
render=function(){zc=0;if(!CS)return;S.tab='ig';CS=CS.filter(c=>Object.values(c.s).some(p=>Object.keys(p).length));
  setH($('#result'),CS.map((c,i)=>{const ks=[...new Set(Object.values(c.s).flatMap(s=>Object.keys(s)))].sort(),a=[];if(!ks.length)return '';
    for(let y=+ks[0].slice(0,4),m=+ks[0].slice(5),e=ks[ks.length-1];;m++){if(m>12){m=1;y++}const k=y+'-'+String(m).padStart(2,'0');a.push(k);if(k>=e)break}
    return chart('c'+i,{daily:true,months:a,cur:null,source:c.src,title:c.t,desc:c.u,series:Object.entries(c.s).map(([n,p])=>({name:n,color:COL[n],pts:p}))})}).join('')
   +'<div class="cnote">챗지피티 26년 7월은 다섯 브랜드 모두 값이 없어 빈칸 · 미국 기준</div>')};
""" + lab + "if(CS)render();else api('/api/monid/charts').then(r=>{CS=r;render()});\n"
    js = js.replace("__DATA__", json.dumps(data, ensure_ascii=False) if data else "null").replace("__COL__", json.dumps(COL, ensure_ascii=False))
    return h[:a] + js + h[b:]
