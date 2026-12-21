"""더우인 화제(#해시태그) 누적 조회수 매일 기록 — 무료, 로그인 없음.

- 키워드마다 화제 번호(meta 'dytag:{kid}' = {"cid","name"})를 정해 두면 하루 한 번 누적 조회수를 dy_snapshots 에 적는다.
- 화면은 '하루 증가분'(오늘 누적 − 어제 누적)을 보여 준다. 기록을 시작한 날부터만 있다(과거치 없음).
- 화제 번호는 seed/dytag.tsv(이름<TAB>화제 번호<TAB>화제 이름)로 넣거나 /api/dy/settag 로 넣는다.
"""
import datetime as dt
import json
import os
import threading
import time

from .db import q, x
from .sources import douyin as src

GAP = 4            # 화제 사이 쉬는 초
LOCK = threading.Lock()
SEED = os.path.join(os.path.dirname(os.path.dirname(__file__)), "seed", "dytag.tsv")


def targets():
    out = []
    for r in q("SELECT key, value FROM meta WHERE key LIKE 'dytag:%'"):
        try:
            v = json.loads(r["value"])
            out.append((int(r["key"][6:]), str(v["cid"]), v.get("name", "")))
        except Exception:
            continue
    return out


def set_tag(kid, cid, name):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"dytag:{kid}", json.dumps({"cid": str(cid), "name": name}, ensure_ascii=False), time.time()))


def load_seed():
    """seed/dytag.tsv 에서 아직 화제가 안 정해진 키워드만 채움."""
    n = 0
    if not os.path.exists(SEED):
        return 0
    have = {k for k, _, _ in targets()}
    ids = {r["name"].lower(): r["id"] for r in q("SELECT id, name FROM keywords")}
    for line in open(SEED, encoding="utf-8"):
        if not line.strip() or line.startswith("#"):
            continue
        p = line.rstrip("\n").split("\t")
        if len(p) < 3:
            continue
        kid = ids.get(p[0].strip().lower())
        if kid and kid not in have:
            set_tag(kid, p[1].strip(), p[2].strip())
            n += 1
    return n


def snap_all(force=False):
    """오늘 아직 안 적은 화제만 누적 조회수 기록. → 적은 수"""
    if not LOCK.acquire(blocking=False):
        return {"busy": True}
    try:
        day = dt.date.today().isoformat()
        done, errs = 0, []
        for kid, cid, name in targets():
            if not force and q("SELECT 1 FROM dy_snapshots WHERE keyword_id=? AND tag=? AND day=?", (kid, cid, day)):
                continue
            try:
                info = src.tag_info(cid)
                if info and info["views"] > 0:
                    x("INSERT OR REPLACE INTO dy_snapshots VALUES(?,?,?,?,?)", (kid, cid, day, info["views"], time.time()))
                    done += 1
                else:
                    errs.append(f"{name}: 값 없음")
            except Exception as e:
                errs.append(f"{name}: {type(e).__name__}")
            time.sleep(GAP)
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", ("dytag:state", json.dumps({"at": day, "done": done, "errs": errs[:10]}, ensure_ascii=False), time.time()))
        return {"done": done, "errs": errs}
    finally:
        LOCK.release()


def _loop():
    time.sleep(90)
    try:
        print("dytag seed", load_seed(), flush=True)
    except Exception as e:
        print("dytag seed err", e, flush=True)
    while True:
        try:
            snap_all()
        except Exception as e:
            print("dytag err", e, flush=True)
        time.sleep(3 * 3600)   # 3시간마다 보고, 그날 이미 적었으면 건너뜀


def start():
    threading.Thread(target=_loop, daemon=True, name="dytag").start()
