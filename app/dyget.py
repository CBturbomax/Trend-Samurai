"""더우인 검색 지수 자동 받기 — Apify 무료 크레딧(매달 5달러)만 씀. 결제 없음.

- 새 낱말: seed/dyword_get.txt 를 위에서부터 한 번씩. 2019년부터 전체 기간을 받음(낱말당 0.01384달러 + 실행당 0.009달러, 한 실행에 10개).
- 그 뒤: 화면에 쓰는 낱말 가운데 마지막 주가 STALE 일 넘게 묵은 것부터 다시 받음(달이 바뀌어 크레딧이 차면 저절로 이어짐).
- 이번 달 Apify 사용액이 CAP 에 닿으면 멈춤. 받은 값은 /data/dyget.json: {낱말: {"at": 날, "w": {월요일: 하루 평균}}}
- 사이트에 수록되지 않은 낱말은 w 가 비고 다시 안 물음.
"""
import collections
import datetime as dt
import json
import pathlib
import threading
import time

from . import amazon as A
from . import config as C

ACTOR = "blueskyscraper~douyin-index-scraper"
F = pathlib.Path(C.DB_PATH).parent / "dyget.json"
LIST = pathlib.Path(__file__).resolve().parent.parent / "seed" / "dyword_get.txt"
N, COST, STALE, CAP = 10, .16, 35, 4.9   # CAP: 무료 5달러를 넘지 않게 여기서 멈춤
STATE = {}


def load():
    try:
        return json.loads(F.read_text())
    except Exception:
        return {}


def _save(d):
    t = F.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")))
    t.replace(F)


def weekly(points):
    """일별 → 월요일 시작 주의 하루 평균. 7일이 다 있는 주만."""
    w = collections.defaultdict(list)
    for p in points or []:
        v = p.get("searchValue")
        if v is not None:
            d = dt.date.fromisoformat(p["date"][:10])
            w[(d - dt.timedelta(days=d.weekday())).isoformat()].append(v)
    ks = sorted(k for k, v in w.items() if len(v) == 7)
    while ks and not sum(w[ks[0]]):
        ks.pop(0)
    return {k: round(sum(w[k]) / 7) for k in ks}


def _todo(d):
    new = [w for w in (l.strip() for l in open(LIST, encoding="utf-8")) if w and not w.startswith("#") and w not in d]
    if new:
        return new
    from . import douyin_brand as B
    old = (dt.date.today() - dt.timedelta(days=STALE)).isoformat()
    return [w for _, _, w in sorted((l, b, w) for w, (l, b) in B.LASTW.items() if l < old and (d.get(w) or {}).get("at", "") < old)]


def _round():
    """10개 받음. 더 할 것이 있으면 True."""
    d = load()
    ws = _todo(d)[:N]
    if not ws:
        STATE.update(stop="다 받음")
        return False
    used = A.usage_usd()
    STATE.update(used=used, next=ws)
    if used is None or used + COST > CAP:
        STATE.update(stop="이번 달 무료 크레딧 끝")
        return False
    items, st, usd = A._run(ACTOR, {"mode": "trend", "keywords": ws, "fullHistory": True, "includeAudience": False,
                                    "includeIndexBreakdown": False, "maxKeywords": N}, max_usd=COST, wait_s=900)
    got = {str(r.get("keyword", "")).lower(): weekly(r.get("points")) for r in items if r.get("type") == "keyword_series"}
    STATE.update(run=st, usd=usd, got=len(got), notes=[str(r)[:200] for r in items if r.get("type") != "keyword_series"][:12])
    if not got:
        STATE.update(stop="받은 것 없음")
        return False
    day = dt.date.today().isoformat()
    for w in ws:
        v = got.get(w.lower())
        if v:
            d[w] = {"at": day, "w": {**(d.get(w) or {}).get("w", {}), **v}}
        elif st == "SUCCEEDED":
            d[w] = {"at": day, "w": (d.get(w) or {}).get("w", {})}
    _save(d)
    return True


def _loop():
    time.sleep(40)
    while True:
        try:
            STATE.pop("stop", None)
            n = 0
            while n < 40 and _round():
                n += 1
                print("더우인 지수", n, STATE.get("got"), STATE.get("usd"), flush=True)
            if n:
                from . import douyin_brand as B
                B.dirty()
        except Exception as e:
            STATE.update(stop="오류", err=str(e)[:300])
            print("더우인 지수 오류", str(e)[:300], flush=True)
        for f in (spikes, related):
            try:
                f()
            except Exception as e:
                STATE[f.__name__ + "_err"] = str(e)[:300]
        STATE["at"] = dt.datetime.utcnow().isoformat()[:16]
        time.sleep(86400)


def start():
    if A._tok():
        threading.Thread(target=_loop, daemon=True, name="dyget").start()


# ───────── 점검용: 사람들이 실제로 친 말(고점 날)과 연관 검색어 ─────────
REL = LIST.with_name("dyword_rel.txt")
FR, FS = F.with_name("dyrel.json"), F.with_name("dyspike.json")


def _read(f):
    try:
        return json.loads(f.read_text())
    except Exception:
        return {}


def spikes():
    """이미 산 결과를 다시 읽어 낱말마다 고점 날의 실제 검색어를 모음(추가 요금 없음)."""
    import requests
    out = _read(FS)
    runs = requests.get(f"{A.API}/acts/{ACTOR}/runs", headers=A._h(), params={"desc": 1, "limit": 50}, timeout=60).json()["data"]["items"]
    for r in runs:
        its = requests.get(f"{A.API}/datasets/{r['defaultDatasetId']}/items", headers=A._h(), timeout=120,
                           params={"format": "json", "clean": "true", "fields": "type,keyword,spikes"}).json()
        for i in its:
            if i.get("type") == "keyword_series":
                out[i["keyword"]] = [[s.get("date"), s.get("topQueries"), [v.get("title", "")[:40] for v in (s.get("topVideos") or [])[:3]]] for s in i.get("spikes") or []]
    FS.write_text(json.dumps(out, ensure_ascii=False))
    return len(out)


def related():
    """seed/dyword_rel.txt 의 낱말마다 연관 검색어(낱말당 0.00313달러). 무료 몫 안에서, 낱말마다 한 번만."""
    while True:
        d = _read(FR)
        ws = [w for w in (l.strip() for l in open(REL, encoding="utf-8")) if w and w[0] != "#" and w not in d][:N]
        used = A.usage_usd()
        if not ws or used is None or used + .042 > 4.98:
            STATE.update(rel=len(d), rel_left=len(ws), used=used)
            return
        items, st, usd = A._run(ACTOR, {"mode": "related", "keywords": ws, "maxKeywords": N}, max_usd=.045, wait_s=600)
        for w in ws:
            d[w] = [i for i in items if str(i.get("keyword", "")).lower() == w.lower()] or [{"none": [str(i)[:200] for i in items][:2]}]
        FR.write_text(json.dumps(d, ensure_ascii=False))
        print("더우인 연관어", ws, st, usd, flush=True)
