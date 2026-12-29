"""화면 자료 저장(12/22): 키워드마다 한 번 계산한 결과를 저장해 두고, 새 자료가 들어온 키워드만 뒤에서 다시 계산.

예전엔 화면을 열 때마다 키워드 자료를 새로 계산했고, 신고가 표(/api/alerts)는 키워드 245개를 통째로 다시 계산해
2~4분씩 서버를 다 써서 다른 화면까지 7~37초로 느려졌음.

- 무엇이 바뀌었나: SQLite 트리거가 touched 표에 적음. 어디서 써도(수집·씨앗·API) 저절로 걸리므로 새 수집을 붙일 때 따로 할 일 없음.
  키워드에 붙는 새 표를 build() 에서 읽게 하면 아래 BY_KID(또는 _meta) 에 그 표만 더할 것.
- 저장: /data/built/<id>.json.gz(화면 전체) · .lite.gz(비교 차트용으로 줄인 것) · .info.json(목록·신고가 표에 쓰는 값).
  서버를 새로 올려도 그대로 씀. 계산 코드가 바뀌면(sig) 전체 화면 자료만 다시 계산.
- 보여주기: 저장분이 있으면 오래됐어도 바로 주고, 다시 계산은 뒤에서.
- 메모리에는 목록에 쓰는 값(info)만 듦. 화면 자료는 누가 볼 때 파일에서 바로 읽어 줌(12/29, 메모리 요금 — 265개를 다 들고 있었음).
"""
import gzip
import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import worker
from .config import DB_PATH
from .db import conn, q, x

DIR = Path(DB_PATH).parent / "built"
MIN_AGE = 600        # 아무도 안 보는 키워드는 새 자료가 와도 10분에 한 번까지만 다시 계산
MIN_AGE_SEEN = 45    # 보고 있는 키워드
B = {}               # kid → {"etag","info"}. 화면 자료(gz·lite)는 파일에만
_LOCKS = {}
_IO = threading.Lock()   # 파일과 꼬리표(etag)를 같이 바꾸고 같이 읽게
_L = threading.Lock()
_SEEN = {}           # kid → 마지막으로 화면에서 부른 시각
_cfg = {}            # main 이 넘겨 주는 계산 함수들
_map = {"t": 0.0, "term": {}, "sub": {}, "own": {}}

BY_KID = ("variants", "subreddits", "candidates", "global_counts", "global_months", "yt_videos", "yt_windows", "yt_snapshots",
          "yt_daily", "yt_filmot", "tt_history", "tt_snapshots", "trends_w", "dy_snapshots")
_META = ("dytag", "amzterms", "ttvid", "full", "ttsrc", "ja", "zh", "rterms")


def _trig(table, expr, when=""):
    """expr 의 {r} 는 NEW/OLD. 이미 적혀 있으면 아무것도 쓰지 않아 수집이 느려지지 않음."""
    for op, r in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
        e = expr.format(r=r)
        w = f" WHEN {when.format(r=r)}" if when else ""
        conn().execute(f"CREATE TRIGGER IF NOT EXISTS tch1_{table}_{op.lower()} AFTER {op} ON {table}{w} BEGIN "
                       f"INSERT INTO touched SELECT {e} WHERE NOT EXISTS(SELECT 1 FROM touched WHERE k={e}); END")


def init_db():
    conn().execute("CREATE TABLE IF NOT EXISTS touched(k TEXT PRIMARY KEY) WITHOUT ROWID")
    for t in BY_KID:
        _trig(t, "'k:'||{r}.keyword_id")
    _trig("keywords", "'k:'||{r}.id")
    _trig("trends", "'k:'||CAST({r}.batch AS INTEGER)")
    _trig("meta", "'k:'||CAST(substr({r}.key,instr({r}.key,':')+1) AS INTEGER)",
          "(" + " OR ".join(f"{{r}}.key GLOB '{p}:[0-9]*'" for p in _META) + ")")
    _trig("mention_windows", "'m:'||lower({r}.sub)||'|'||{r}.term")
    _trig("sub_monthly", "'s:'||lower({r}.sub)")
    _trig("ip_counts", "'s:'||lower({r}.sub)")


def setup(build, info, lite, sig_src):
    """build(kid)→화면 자료, info(d)→목록용 값, lite(d)→비교용, sig_src: 바뀌면 다시 계산해야 하는 코드 글자."""
    _cfg.update(build=build, info=info, lite=lite, sig=hashlib.sha1("\n".join(sig_src).encode()).hexdigest()[:12])


def load():
    DIR.mkdir(parents=True, exist_ok=True)
    ids = {r["id"] for r in q("SELECT id FROM keywords")}

    def one(kid):
        try:
            info = json.loads((DIR / f"{kid}.info.json").read_text(encoding="utf-8"))
            if (DIR / f"{kid}.json.gz").stat().st_size and (DIR / f"{kid}.lite.gz").stat().st_size:
                B[kid] = {"etag": info["etag"], "info": info}
        except FileNotFoundError:
            pass
        except Exception as e:   # 쓰다 만 파일 → 없는 셈 치고 다시 계산
            print("cache load:", kid, type(e).__name__, e, flush=True)
    with ThreadPoolExecutor(16) as ex:   # 파일 800개를 하나씩 읽으면 디스크를 800번 기다림 → 한꺼번에(서버가 새로 뜨는 시간을 줄임)
        list(ex.map(one, ids))
    print(f"cache: 저장된 키워드 {len(B)}/{len(ids)}", flush=True)


def _put(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def rebuild(kid, fresh=True):
    """fresh=False: 다른 요청이 계산하는 걸 기다렸다가 그 결과를 같이 씀(같은 계산을 여러 번 하지 않게)."""
    with _L:
        lock = _LOCKS.setdefault(kid, threading.Lock())
    asked = time.time()
    with lock:
        b = B.get(kid)
        if b and b["info"].get("sig") == _cfg["sig"] and (not fresh or b["info"]["at"] > asked):
            return b
        t0 = time.time()
        x("DELETE FROM touched WHERE k=?", (f"k:{kid}",))   # 계산하는 사이에 들어온 자료는 다시 적히므로 놓치지 않음
        try:
            d = _cfg["build"](kid)
            info = _cfg["info"](d)
        except Exception:
            x("INSERT OR IGNORE INTO touched VALUES(?)", (f"k:{kid}",))
            raise
        raw = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode()
        gz = gzip.compress(raw, 6)
        lite = gzip.compress(json.dumps(_cfg["lite"](d), ensure_ascii=False, separators=(",", ":")).encode(), 6)
        info.update(at=t0, sec=round(time.time() - t0, 2), day=d["today"], sig=_cfg["sig"], etag=hashlib.sha1(raw).hexdigest()[:16])
        b = {"etag": info["etag"], "info": info}
        with _IO:
            _put(DIR / f"{kid}.json.gz", gz)
            _put(DIR / f"{kid}.lite.gz", lite)
            _put(DIR / f"{kid}.info.json", json.dumps(info, ensure_ascii=False).encode())
            B[kid] = b
        return b


def get(kid, fresh=False, seen=True):
    """저장분을 바로. 없거나, 계산 코드가 바뀌었거나, 방금 고친 것(fresh)이면 지금 계산."""
    if seen:
        _SEEN[kid] = time.time()
    b = B.get(kid)
    if not b or b["info"].get("sig") != _cfg["sig"] or (fresh and is_dirty(kid)):
        b = rebuild(kid, fresh)
    return b


def body(kid, fresh=False, lite=False, seen=True):
    """→ (압축된 화면 자료, 꼬리표). 파일이 없어졌으면 다시 계산."""
    b = get(kid, fresh, seen)
    for last in (0, 1):
        with _IO:
            b = B.get(kid) or b
            try:
                return (DIR / f"{kid}.{'lite' if lite else 'json'}.gz").read_bytes(), b["etag"]
            except FileNotFoundError:
                if last:
                    raise
        b = rebuild(kid)


def is_dirty(kid):
    sync()
    return bool(q("SELECT 1 FROM touched WHERE k=?", (f"k:{kid}",)))


def drop(kid):
    B.pop(kid, None)
    for ext in ("json.gz", "lite.gz", "info.json"):
        try:
            (DIR / f"{kid}.{ext}").unlink()
        except OSError:
            pass


def infos():
    """키워드 → 목록용 값(저장된 것만)."""
    return {kid: b["info"] for kid, b in list(B.items())}


def _maps():
    """레딧 커뮤니티·검색어 → 그걸 쓰는 키워드."""
    if time.time() - _map["t"] > 300:
        term, sub, own = {}, {}, {}
        for r in q("SELECT keyword_id, lower(name) n, kind FROM subreddits"):
            (own if r["kind"] == "own" else sub).setdefault(r["n"], set()).add(r["keyword_id"])
        for r in q("SELECT id FROM keywords"):
            ts = worker.reddit_terms(r["id"])
            for t in ts + ["c:" + t for t in ts[:1]]:
                term.setdefault(t, set()).add(r["id"])
        _map.update(t=time.time(), term=term, sub=sub, own=own)
    return _map


_SY = threading.Lock()


def sync():
    """커뮤니티·검색어로 적힌 변화를 키워드로 풀어 적음."""
    with _SY:
        ks = [r["k"] for r in q("SELECT k FROM touched WHERE k<'k' OR k>='l'")]
        if not ks:
            return
        m, kids = _maps(), set()
        for k in ks:
            if k[0] == "s":
                kids |= m["own"].get(k[2:], set())
            else:
                sb, _, t = k[2:].partition("|")
                kids |= m["sub"].get(sb, set()) & m["term"].get(t, set())
        x("BEGIN")
        for k in ks:
            x("DELETE FROM touched WHERE k=?", (k,))
        for i in kids:
            x("INSERT OR IGNORE INTO touched VALUES(?)", (f"k:{i}",))
        x("COMMIT")


def _next():
    """다음에 다시 계산할 키워드: 보고 있는 것 → 아직 없는 것 → 날짜가 바뀐 것·새 자료가 온 것(오래된 순)."""
    sync()
    now, day = time.time(), worker.today().isoformat()
    dirty = {int(r["k"][2:]) for r in q("SELECT k FROM touched WHERE k>='k' AND k<'l'")}
    ids = [r["id"] for r in q("SELECT k.id FROM keywords k LEFT JOIN krank r ON r.keyword_id=k.id ORDER BY IFNULL(r.rank,9999), k.id")]
    best = None
    for i, kid in enumerate(ids):
        info = (B.get(kid) or {}).get("info")
        if not info:
            c = (1, i)
        else:
            seen = now - _SEEN.get(kid, 0) < 600
            if info.get("sig") != _cfg["sig"]:
                c = (2, i)
            elif (kid in dirty or info.get("day") != day) and now - info["at"] > (MIN_AGE_SEEN if seen else MIN_AGE):
                c = (0 if seen else 3, info["at"])
            else:
                continue
        if best is None or c < best[0]:
            best = (c, kid)
    for kid in dirty - set(ids):   # 지운 키워드
        x("DELETE FROM touched WHERE k=?", (f"k:{kid}",))
        drop(kid)
    return best


def _loop():
    while True:
        try:
            n = _next()
            if not n:
                time.sleep(5)
                continue
            t = time.time()
            rebuild(n[1])
            time.sleep(max(0.05, (time.time() - t) * (0.5 if n[0][0] < 2 else 2)))   # 화면 요청·수집이 밀리지 않게 쉬엄쉬엄
        except Exception as e:
            print("cache:", type(e).__name__, e, flush=True)
            try:
                if conn().in_transaction:
                    x("ROLLBACK")
            except Exception:
                pass
            time.sleep(10)


def start():
    threading.Thread(target=_loop, daemon=True, name="cache").start()


def state():
    inf = infos()
    return {"keywords": q("SELECT COUNT(*) n FROM keywords")[0]["n"], "built": len(inf),
            "old_code": sum(1 for i in inf.values() if i.get("sig") != _cfg["sig"]),
            "waiting": q("SELECT COUNT(*) n FROM touched")[0]["n"],
            "slow": sorted(([i["keyword"], i["sec"]] for i in inf.values()), key=lambda r: -r[1])[:10],
            "sec_sum": round(sum(i["sec"] for i in inf.values()), 1)}
