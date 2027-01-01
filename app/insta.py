"""인스타그램 공식 계정 릴스: 올린 달마다 조회수 합·업로드 수(모니드 무료 API, 시안 시험 중 2027-01-02).

- 값은 '그 달에 올린 릴스의 지금까지 누적 조회수'라 최근 달은 아직 덜 찼음.
- 한 번에 12개씩 과거로 넘김. 넘기던 자리(cursor)를 적어 두어 서버를 새로 올려도 이어 받음.
"""
import time

from . import monid as M
from .db import q, x

UNTIL = "2025-01-01"
ACC = {"medicube": ["medicube_global_official"], "rhode": ["rhode"], "casio": ["gshock_casio_official"],
       "blokees": ["blokees_official", "blokees", "blokeesofficial", "blokees_global", "blokees.official"]}   # 후보가 여럿이면 팔로워가 가장 많은 곳


def _followers(p):
    if isinstance(p, dict):
        for k, v in p.items():
            if "follower" in k.lower() and isinstance(v, (int, float)):
                return v
            r = _followers(v)
            if r is not None:
                return r
    return None


def pick(name):
    st = M.get(f"ig:{name}") or {}
    if st.get("handle"):
        return st
    tried = st.get("tried") or {}
    for h in ACC[name]:
        if h in tried:
            continue
        try:
            p = M.run("/free/instagram/profile", M.loc("/free/instagram/profile", {"handle": h}))
            tried[h] = {"f": _followers(p), "p": M.shape(p)}
        except M.Quota:
            raise
        except Exception as e:
            tried[h] = {"err": str(e)[:80]}
        M.put(f"ig:{name}", {"tried": tried})
    ok = {h: t["f"] or 0 for h, t in tried.items() if "f" in t}
    st = {"tried": tried, "handle": max(ok, key=ok.get) if ok else None, "oldest": "9999", "done": not ok}
    M.put(f"ig:{name}", st)
    return st


def step():
    """한 장 더 받음. 가장 덜 거슬러 간 계정부터. 할 일이 없으면 False."""
    x("CREATE TABLE IF NOT EXISTS ig_reels(handle TEXT, id TEXT, day TEXT, views INTEGER, likes INTEGER, comments INTEGER, updated_at REAL, PRIMARY KEY(handle,id))")
    sts = {n: pick(n) for n in ACC}
    todo = [n for n, s in sts.items() if not s.get("done")]
    if not todo:
        return False
    n = max(todo, key=lambda n: sts[n]["oldest"])
    s = sts[n]
    ep = "/free/instagram/reels"
    try:
        o = M.run(ep, M.loc(ep, {"handle": s["handle"], "limit": 12, **({"cursor": s["cursor"]} if s.get("cursor") else {})})) or {}
    except M.Quota:
        raise
    except Exception as e:
        s["fail"] = s.get("fail", 0) + 1
        s["err"] = str(e)[:200]
        s["done"] = s["fail"] >= 4
        M.put(f"ig:{n}", s)
        return True
    rs = [r for r in o.get("reels") or [] if r.get("postedAt")]
    for r in rs:
        x("INSERT OR REPLACE INTO ig_reels VALUES(?,?,?,?,?,?,?)", (s["handle"], r["id"], r["postedAt"][:10], r.get("views"), r.get("likes"), r.get("comments"), time.time()))
    s["cursor"] = o.get("nextCursor")
    s["pages"] = s.get("pages", 0) + 1
    s["fail"] = 0
    if rs:   # 고정 게시물(오래된 것)이 첫 장에 섞일 수 있어 그 장의 '가장 최근' 날짜로 판단
        s["oldest"] = max(r["postedAt"][:10] for r in rs)
    s["done"] = not s["cursor"] or s["oldest"] < UNTIL
    s["end"] = not s["cursor"]
    M.put(f"ig:{n}", s)
    return True


def data():
    out = {}
    for n in ACC:
        s = M.get(f"ig:{n}") or {}
        rows = q("SELECT substr(day,1,7) m, COUNT(*) n, SUM(views) v, SUM(views IS NULL) nul FROM ig_reels WHERE handle=? GROUP BY 1 ORDER BY 1", (s.get("handle"),)) if s.get("handle") else []
        out[n] = {**{k: s.get(k) for k in ("handle", "oldest", "done", "end", "pages", "err", "tried")}, "months": " ".join(f"{r['m']}:{r['n']}:{r['v'] or 0}:{r['nul']}" for r in rows)}
    return out
