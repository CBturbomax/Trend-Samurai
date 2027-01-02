"""구글 지도 매장 리뷰 시험: 리뷰가 달린 달·언어만 셈(작성자 정보는 받지도 남기지도 않음).

Apify 무료 크레딧(매달 5달러)만 씀 — 아마존 수집(1일·16일) 몫 RESERVE 를 남기고, 한 매장에 MAX_USD 까지.
"""
import datetime as dt
import json
import re
import threading

from . import amazon as A
from . import monid as M

ACTOR = "compass~google-maps-reviews-scraper"
PLACES = {"올리브영 명동타운": "ChIJ9XDV4O-ifDURKjI94KEc1h4"}
MAX_USD, RESERVE = 2.0, 1.0


def lang(r):
    """리뷰 언어: 구글이 적어 준 값, 없으면 글자 모양으로. 글 없이 별점만이면 '별점만'."""
    t = (r.get("text") or "").strip()
    if not t:
        return "별점만"
    g = (r.get("originalLanguage") or "").lower()[:2]
    if not g:
        g = ("ko" if re.search(r"[가-힣]", t) else "ja" if re.search(r"[ぁ-んァ-ン]", t) else "zh" if re.search(r"[一-龥]", t)
             else "th" if re.search(r"[ก-๙]", t) else "ru" if re.search(r"[а-яА-Я]", t) else "?")
    return g


def go():
    for name, pid in PLACES.items():
        k = f"gmap:{pid}"
        if M.get(k) or M.get(k + ":try"):
            continue
        used = A.usage_usd()
        room = None if used is None else A.BUDGET_USD - RESERVE - used
        print("지도리뷰", name, "이번 달 사용액", used, "쓸 수 있는 몫", room, flush=True)
        if room is None or room < .3:
            M.put(k + ":state", {"stop": "무료 크레딧 부족", "used": used})
            continue
        M.put(k + ":try", 1)   # 실패해도 저절로 다시 사지 않음
        try:
            items, st, usd = A._run(ACTOR, {"placeIds": [pid], "maxReviews": 5000, "reviewsSort": "newest", "language": "en",
                                            "reviewsOrigin": "google", "personalData": False}, max_usd=round(min(MAX_USD, room), 2))
        except Exception as e:
            M.put(k + ":state", {"err": str(e)[:300]})
            print("지도리뷰 오류", str(e)[:300], flush=True)
            continue
        rows = [[(r.get("publishedAtDate") or "")[:10], lang(r), r.get("stars"), len(r.get("text") or "")] for r in items if r.get("publishedAtDate")]
        M.put(k, {"name": name, "rows": rows})
        M.put(k + ":state", {"status": st, "usd": usd, "items": len(items), "dated": len(rows), "at": dt.date.today().isoformat(),
                             "keys": sorted(items[0])[:60] if items else []})
        print("지도리뷰 끝", name, st, usd, len(items), len(rows), flush=True)


def table():
    out = {}
    for name, pid in PLACES.items():
        d = M.get(f"gmap:{pid}") or {}
        by = {}
        for day, l, s, n in d.get("rows", []):
            by.setdefault(day[:7], {}).setdefault(l, 0)
            by[day[:7]][l] += 1
        out[name] = {"state": M.get(f"gmap:{pid}:state"), "months": {m: json.dumps(dict(sorted(v.items(), key=lambda e: -e[1])), ensure_ascii=False) for m, v in sorted(by.items())}}
    return out


def start():
    if A._tok():
        threading.Thread(target=go, daemon=True, name="gmaps").start()
