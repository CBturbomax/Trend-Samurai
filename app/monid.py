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
import re
import threading
import time

import requests

from .db import q, x

BASE = "https://api.monid.ai"
HOUR_MAX, DAY_MAX = 47, 190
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
    out = {"ts": time.time(), "key": bool(key()), "spec": {}}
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
    if out["spec"] or not get("monid:probe"):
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


# ── 키워드마다: 최근 한 달 레딧 인기 글 + 댓글 많은 글의 댓글, 틱톡 인기 영상 ──
STALE = 6 * 86400      # 이보다 오래된 키워드를 다시 받음
AUTO_DAY = 130         # 저절로 도는 몫(나머지는 화면에서 연 키워드용)
_want = []             # 화면에서 연 키워드(먼저 받음)


def _terms(kid):
    from . import worker
    name = q("SELECT name FROM keywords WHERE id=?", (kid,))[0]["name"]
    vs = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))]
    return list(dict.fromkeys(t.lower() for t in (worker.reddit_terms(kid) or []) + [name] + vs if t and not t.startswith("/")))


# 흔한 낱말과 겹치는 키워드: (검색어, 글에 같이 있어야 하는 말)
CTX = {
    "on running": ("on cloud running shoes", r"shoe|sneaker|running|runner|cloud(monster|tilt|surfer|nova|stratus|boom|swift|runner|x|\s?[56]\b)|trainer|marathon"),
    "rhode": ("rhode skin", r"skin|hailey|bieber|lip|peptide|blush|glaz|sephora|makeup|beauty"),
    "celsius": ("celsius energy drink", r"energy|drink|caffeine|flavou?r|alani|monster|can\b"),
    "yeti": ("yeti cooler", r"cooler|tumbler|rambler|cup|mug|bottle|stanley|tundra|hopper"),
    "steam": ("steam games", r"game|valve|deck|machine|sale|wishlist"),
    "cava": ("cava restaurant", r"bowl|restaurant|chipotle|sweetgreen|mediterranean|pita|harissa|stock|fast.?casual"),
    "hims": ("hims hers", r"hers|hair|glp|semaglutide|wegovy|telehealth|finasteride|minoxidil|stock"),
    "human made": ("human made nigo", r"nigo|streetwear|hoodie|jacket|tee\b|shirt|heart|japan|w2c|fit"),
    "refa": ("refa hair", r"hair|brush|shower|iron|dryer|carat|roller|face|mtg|japan"),
}


def _hit(terms, text, name=""):
    """글에 키워드가 실제로 들었나. 모니드 검색은 비슷한 글도 섞어 줌. 붙여 쓴 해시태그(#oncloud)는 낱말 하나 안에서만 봄."""
    flat = lambda t: re.sub(r"[\W_]+", "", t.lower())
    low = text.lower()
    words = [flat(w) for w in text.split()]
    ok = any(re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", low) or (len(flat(t)) >= 6 and any(flat(t) in w for w in words)) for t in terms)
    return ok and (name not in CTX or bool(re.search(CTX[name][1], low)))


def _recent(s, days=35):
    return (s or "")[:10] >= (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=days)).isoformat()


def collect(kid):
    terms = _terms(kid)
    name = q("SELECT name FROM keywords WHERE id=?", (kid,))[0]["name"]
    word = CTX[name][0] if name in CTX else terms[0]
    old = get(f"soc:{kid}") or {}
    out = {"at": time.strftime("%Y-%m-%d", time.gmtime()), "reddit": old.get("reddit"), "tiktok": old.get("tiktok"), "talk": old.get("talk")}
    err = []
    try:
        ep = "/free/reddit/search"
        ps = (run(ep, loc(ep, {"query": word, "sort": "top", "postedWithin": "this-month", "limit": 25})) or {}).get("posts") or []
        ps = [p for p in ps if _recent(p.get("postedAt")) and _hit(terms, f"{p.get('title') or ''} {p.get('text') or ''} {p.get('subreddit') or ''}", name)]
        out["reddit"] = [{"title": (p.get("title") or "")[:200], "url": p.get("url"), "sub": p.get("subreddit"), "day": p["postedAt"][:10],
                          "likes": p.get("likes") or 0, "comments": p.get("comments") or 0} for p in sorted(ps, key=lambda p: -(p.get("likes") or 0))][:10]
        out["talk"] = None
        top = max(out["reddit"], key=lambda p: p["comments"], default=None)
        if top and top["comments"] >= 5:
            ep = "/free/reddit/comments"
            cs = (run(ep, loc(ep, {"post": top["url"], "limit": 25})) or {}).get("comments") or []
            cs = [{"text": c["text"].strip()[:400], "likes": c.get("likes") or 0} for c in cs
                  if (c.get("text") or "").strip() not in ("", "[deleted]", "[removed]") and "i am a bot" not in c["text"].lower()]
            out["talk"] = {"title": top["title"], "url": top["url"], "rows": sorted(cs, key=lambda c: -c["likes"])[:5]}
    except Quota:
        raise
    except Exception as e:
        err.append(f"레딧 {type(e).__name__}: {e}"[:200])
    try:
        ep = "/free/tiktok/search"
        vs = (run(ep, loc(ep, {"query": word, "sortBy": "most-liked", "postedWithin": "this-month", "limit": 20})) or {}).get("videos") or []
        vs = [v for v in vs if _recent(v.get("postedAt")) and _hit(terms, f"{v.get('text') or ''} {(v.get('author') or {}).get('handle') or ''}", name)]   # 기간 밖 영상도 섞여 와서 다시 거름
        out["tiktok"] = [{"title": (v.get("text") or "")[:160], "url": v.get("url"), "by": (v.get("author") or {}).get("handle"), "day": v["postedAt"][:10],
                          "views": v.get("views") or 0, "likes": v.get("likes") or 0} for v in sorted(vs, key=lambda v: -(v.get("views") or 0))][:10]
    except Quota:
        raise
    except Exception as e:
        err.append(f"틱톡 {type(e).__name__}: {e}"[:200])
    out["err"] = err
    put(f"soc:{kid}", out)


def social(kid):
    """화면용. 없거나 오래됐으면 먼저 받을 줄에 세움."""
    r = q("SELECT value, updated_at FROM meta WHERE key=?", (f"soc:{kid}",))
    d = json.loads(r[0]["value"]) if r else {}
    old = not r or time.time() - r[0]["updated_at"] > STALE
    if old and key() and kid not in _want and len(_want) < 20 and q("SELECT 1 FROM keywords WHERE id=?", (kid,)):
        _want.append(kid)
    return {**d, "pending": kid in _want and not r}


def hist_test():
    """한 번만: 계정 게시물을 몇 장 넘기면 얼마나 과거까지 가는지(무료 몫), 유료 도구는 이름·가격만(부르지 않음)."""
    if get("monid:hist"):
        return
    out = {"walk": {}, "paid": {}}
    for ep, h, lim in (("/free/instagram/reels", "medicube_global_official", 12), ("/free/instagram/reels", "rhode", 12),
                       ("/free/tiktok/videos", "medicube_global_official", 10), ("/free/tiktok/videos", "rhode", 10)):
        cur, rows = None, []
        for _ in range(4):
            try:
                o = run(ep, loc(ep, {"handle": h, "limit": lim, **({"cursor": cur} if cur else {})})) or {}
            except Exception as e:
                rows.append({"err": str(e)[:200]})
                break
            v = o.get("videos") or o.get("reels") or o.get("posts") or []
            d = sorted((i.get("postedAt") or "")[:10] for i in v)
            cur = o.get("cursor") or o.get("nextCursor")
            rows.append({"n": len(v), "from": d[0] if d else None, "to": d[-1] if d else None, "views": sum(i.get("views") or 0 for i in v),
                         "keys": list(o), "cursor": str(cur)[:60]})
            if not cur:
                break
        out["walk"][f"{ep} {h}"] = rows
    for w in ("historical search volume", "website traffic history", "google trends", "app downloads history", "amazon sales rank history", "keepa", "tiktok shop sales", "follower growth history", "job postings history"):
        try:
            r = requests.get(BASE + "/public/v1/endpoints", params={"q": w, "limit": 8}, timeout=40).json()
            out["paid"][w] = [[e["provider"], e["endpoint"], e["displayName"][:60], (e["price"].get("amount") or {}).get("value"), e["price"].get("type"),
                               (e["price"].get("flatFee") or {}).get("value")] for e in r.get("items", [])]
        except Exception as e:
            out["paid"][w] = str(e)[:150]
    put("monid:hist", out)


def _loop():
    try:
        probe()
        hist_test()
    except Exception as e:
        print("monid probe 실패", e, flush=True)
    nxt = time.time() + 30
    ig = True
    while True:
        kid = None
        try:
            if _want:
                kid = _want[0]
            elif ig:   # 인스타그램 시안용 과거 자료를 먼저
                from . import insta
                try:
                    ig = insta.step()
                except Quota:
                    time.sleep(120)
            elif time.time() >= nxt:
                nxt = time.time() + 86400 / (AUTO_DAY / 3)   # 키워드 하나에 3건 → 하루에 고르게
                if time.time() - ((get("monid:probe") or {}).get("ts") or 0) > 86400:
                    probe()   # 무료 목록이 바뀌었는지 하루 한 번 확인(유료로 바뀐 도구는 저절로 빠짐)
                r = q("SELECT k.id, m.updated_at u FROM keywords k LEFT JOIN krank r ON r.keyword_id=k.id "
                      "LEFT JOIN meta m ON m.key='soc:'||k.id WHERE m.updated_at IS NULL OR m.updated_at<? "
                      "ORDER BY m.updated_at IS NOT NULL, IFNULL(r.rank,9999), m.updated_at LIMIT 1", (time.time() - STALE,))
                kid = r[0]["id"] if r else None
            if kid:
                collect(kid)
        except Quota:
            if kid in _want:
                _want.remove(kid)
            nxt = time.time() + 1800
            kid = None
        except Exception as e:
            print("monid", kid, type(e).__name__, str(e)[:200], flush=True)
        if kid in _want:
            _want.remove(kid)
        time.sleep(3)


def status():
    _, h, d = used()
    return {"key": bool(key()), "hour": h, "day": d, "stop": get("monid:stop"), "free": get("monid:free", {}), "done": q("SELECT COUNT(*) n FROM meta WHERE key LIKE 'soc:%'")[0]["n"], "n_spec": len((get("monid:probe") or {}).get("spec") or {})}


def start():
    if key():
        threading.Thread(target=_loop, daemon=True, name="monid").start()
