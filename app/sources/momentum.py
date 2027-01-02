"""Momentum Commerce 무료 도구 'Amazon Search Trends'(공개, 로그인 없음) — 아마존 미국 검색어 월별 검색량 추정.
검색어(단어 포함 매칭)들의 월별 추정치를 합쳐 키워드 하나의 월별 값으로 씀. 사용자 요청으로 연결."""
import json
import time
import urllib.parse

import requests

B = "https://www.momentumcommerce.com"
PAGE = B + "/velocity/apps/amazon-search-trends"
_st = {"s": None, "t": 0.0, "h": None}


def _session():
    if _st["s"] is None or time.time() - _st["t"] > 1800:
        s = requests.Session()
        s.headers["User-Agent"] = "Mozilla/5.0 (keyword-tracker)"
        s.get(PAGE, timeout=30)
        tok = urllib.parse.unquote(s.cookies.get("XSRF-TOKEN", ""))
        _st.update(s=s, t=time.time(), h={"X-XSRF-TOKEN": tok, "Accept": "application/json",
                                         "X-Requested-With": "XMLHttpRequest", "Referer": PAGE})
    return _st["s"], _st["h"]


def monthly(term, start="2022-01-01", end=None):
    """{'2025-10': 95207, ...} — term이 들어간 아마존 검색어들의 월별 추정 검색량 합. 검색어가 없으면 {}."""
    s, h = _session()
    r = s.post(B + "/api/branded-search/search-terms", json={"search": term.lower()}, headers=h, timeout=60)
    if r.status_code in (401, 419):
        _st["s"] = None
        s, h = _session()
        r = s.post(B + "/api/branded-search/search-terms", json={"search": term.lower()}, headers=h, timeout=60)
    r.raise_for_status()
    terms = sorted({x["term"] for x in r.json().get("terms", [])})
    if not terms:
        return {}
    end = end or time.strftime("%Y-%m-%d")
    r = s.post(B + "/api/branded-search/volumes", json={"terms": terms, "start": start, "end": end}, headers=h, timeout=120)
    r.raise_for_status()
    out, by = {}, {}

    def row(x):   # 답이 한 번에 수 MB 라, 줄을 다 펼쳐 쥐지 않고 읽는 족족 달별로 더함(다 펼치면 메모리가 수백 MB 로 뛰고 그 뒤로도 다 안 내려옴)
        if "month" not in x or "search_term" not in x:
            return x
        m, v = x["month"][:7], (x.get("volume") or 0)
        out[m] = out.get(m, 0) + v
        t = by.setdefault(x["search_term"], {})
        t[m] = t.get(m, 0) + v
    json.loads(r.content, object_hook=row)
    monthly.terms = {t: {m: round(v) for m, v in ms.items()} for t, ms in by.items()}   # 검색어별(마지막 호출)
    return {m: round(v) for m, v in out.items()}
