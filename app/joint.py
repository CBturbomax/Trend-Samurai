"""묶음 '크기 비교': 여러 키워드를 구글 트렌드에 같이 넣어 같은 기준(전체 최고=100)으로 받음.

구글은 요청마다 그 안의 최고를 100으로 맞춰서, 따로 받은 키워드끼리는 높이 비교가 안 됨.
한 번에 5개까지라 '기준 검색어'(첫 키워드의 첫 표기)를 매 요청에 같이 넣고, 기준 값의 비율로 이어 붙임.
키워드 값 = 그 키워드 표기들의 합(사이트 다른 차트와 같은 방식).
"""
import datetime as dt
import json
import threading
import time

from .db import q, x
from .sources import trends

_RUN = set()


def _key(names, gprop):
    return f"joint:{gprop}:" + "|".join(names)


def get(names, gprop="web"):
    """캐시(7일)가 있으면 그것, 없거나 오래됐으면 뒤에서 새로 받기 시작."""
    k = _key(names, gprop)
    row = q("SELECT value, updated_at FROM meta WHERE key=?", (k,))
    old = json.loads(row[0]["value"]) if row else None
    if (not row or time.time() - row[0]["updated_at"] > 7 * 86400) and k not in _RUN:
        _RUN.add(k)
        threading.Thread(target=_compute, args=(names, gprop, k), daemon=True).start()
    return old or {"pending": True}


def _compute(names, gprop, k):
    try:
        terms = {}
        for n in names:
            kid = q("SELECT id FROM keywords WHERE name=?", (n,))
            ts = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid[0]["id"],))] if kid else []
            terms[n] = ts or [n]
        anchor = terms[names[0]][0]
        rest = [(n, t) for n in names for t in terms[n] if t != anchor]
        g = "" if gprop == "web" else gprop
        vals, ref = {anchor: None}, None
        chunks = [rest[i:i + 4] for i in range(0, len(rest), 4)] or [[]]
        for ch in chunks:
            ask = [anchor] + [t for _, t in ch]
            for tryn in range(3):
                try:
                    data = trends.fetch_weekly(ask, g, "")
                    break
                except trends.TrendsBlocked:
                    time.sleep(90 * (tryn + 1))
            else:
                raise RuntimeError("구글 트렌드가 막힘")
            done = {t: {w: v for w, v, p in rows if not p} for t, rows in data.items()}
            a = done.get(anchor, {})
            if ref is None:
                ref, f = a, 1.0
                vals[anchor] = a
            else:
                common = [w for w in ref if w in a]
                sa, sr = sum(a[w] for w in common), sum(ref[w] for w in common)
                if not sa:
                    continue   # 기준이 0이면 이어 붙일 수 없음
                f = sr / sa
            for _, t in ch:
                vals[t] = {w: v * f for w, v in done.get(t, {}).items()}
            time.sleep(12)
        weeks = sorted(ref or {})
        series = {}
        for n in names:
            series[n] = {w: sum((vals.get(t) or {}).get(w, 0) for t in terms[n]) for w in weeks}
        mx = max([v for s in series.values() for v in s.values()] or [1]) or 1
        series = {n: {w: round(v / mx * 100, 2) for w, v in s.items()} for n, s in series.items()}
        out = {"at": dt.date.today().isoformat(), "anchor": anchor, "terms": terms, "series": series}
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, json.dumps(out, ensure_ascii=False), time.time()))
    except Exception as e:
        print("joint:", names, type(e).__name__, e, flush=True)
    finally:
        _RUN.discard(k)
