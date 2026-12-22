"""'크기 비교': 여러 키워드를 구글 트렌드에 같이 넣어 같은 기준(전체 최고=100)으로 받음.

구글은 요청마다 그 안의 최고를 100으로 맞춰서, 따로 받은 키워드끼리는 높이 비교가 안 됨.
(따로 받은 0~100 값만으로는 맞출 방법이 없음 — 두 요청에 같이 든 검색어가 있어야 비율을 앎.)
한 번에 5개까지라 '기준 검색어'(첫 키워드의 첫 표기)를 매 요청에 같이 넣고, 기준 값의 비율로 이어 붙임.
키워드 값 = 그 키워드 표기들의 합(사이트 다른 차트와 같은 방식).

묶음(라인별·비교)뿐 아니라 화면에서 아무 키워드나 여러 개 골라도 씀(12/21).
구글이 이 서버를 자주 막아서: 막혀 쉬는 중이면 요청하지 않고, 직전 구글 요청과 90초는 띄우고,
실패하면 30분은 다시 시도하지 않음. 요청 뒤엔 일반 수집 줄도 간격만큼 미룸.
"""
import datetime as dt
import json
import threading
import time

from . import autotune
from .db import q, x
from .sources import trends

_RUN = set()
_LOCK = threading.Lock()   # 크기 비교끼리도 한 번에 하나씩만 구글에 물음
FAIL_WAIT = 1800


def _key(names, gprop, geo):
    return f"joint:{gprop}:" + ("" if geo == "WW" else geo + ":") + "|".join(names)


def _paused_until():
    """일반 수집이 구글에 막혀 쉬는 중이면 그 끝 시각(worker._trends_pause 와 같은 계산)."""
    r = q("SELECT value, updated_at FROM meta WHERE key='trends_blocks'")
    if not r or r[0]["value"] in ("0", ""):
        return 0.0
    n = int(r[0]["value"])
    until = r[0]["updated_at"] + min(2400 * 2 ** (n - 1), 6 * 3600)
    return until if until > time.time() else 0.0


def get(names, gprop="web", geo="WW"):
    """캐시(7일)가 있으면 그것, 없거나 오래됐으면 뒤에서 새로 받기 시작."""
    k = _key(names, gprop, geo)
    row = q("SELECT value, updated_at FROM meta WHERE key=?", (k,))
    old = json.loads(row[0]["value"]) if row else None
    stale = not row or time.time() - row[0]["updated_at"] > 7 * 86400
    if stale and k not in _RUN:
        fail = q("SELECT updated_at FROM meta WHERE key=?", (k + ":fail",))
        wait = max(_paused_until(), fail[0]["updated_at"] + FAIL_WAIT if fail else 0.0)
        if wait > time.time():
            return old or {"pending": True, "blocked": int(wait)}
        _RUN.add(k)
        threading.Thread(target=_compute, args=(names, gprop, geo, k), daemon=True).start()
    return old or {"pending": True}


def _ask(terms, g, geo):
    with _LOCK:
        last = max([t for t, _ in autotune.STATS["trends"]] or [0])
        if time.time() - last < 90:
            time.sleep(90 - (time.time() - last))
        try:
            data = trends.fetch_weekly(terms, g, "" if geo == "WW" else geo)
        except trends.TrendsBlocked:
            autotune.record("trends", False)
            raise
        autotune.record("trends", True)
        try:   # 일반 수집 줄이 바로 이어서 묻지 않게
            from .worker import _trends_gap
            _trends_gap()
        except Exception:
            pass
        return data


def _zeros(vals):
    vals = vals[-104:]
    return sum(1 for v in vals if not v) / len(vals) if vals else 1.0


def fill_missing(out):
    """아직 구글 줄을 기다리는 키워드의 '흐름 비교' 주간 선을, 크기 비교로 이미 받아 둔 값으로 먼저 채움.

    같은 구글 주간 값이라 자기 최고를 100으로 다시 맞추면 흐름은 같음. updated_at 을 옛날로 적어
    원래 수집은 그대로 진행되고, 받으면 통째로 바뀜. 이미 받은 자료는 건드리지 않음."""
    for n, s in (out.get("series") or {}).items():
        kid = q("SELECT id FROM keywords WHERE name=?", (n,))
        mx = max(s.values(), default=0)
        if not kid or mx <= 0:
            continue
        kid = kid[0]["id"]
        if q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop='web' AND geo=? LIMIT 1", (kid, out["geo"])):
            continue
        for w, v in s.items():
            x("INSERT OR IGNORE INTO trends_w VALUES(?,?,?,?,?,?,?)",
              (kid, "web", out["geo"], w, round(v / mx * 100, 1), 0, "2000-01-01T00:00:00+00:00"))
        print("joint fill:", n, out["geo"], len(s), flush=True)


def fill_all():
    """서버 시작 때: 저장돼 있는 크기 비교 값으로 빈 키워드를 채움."""
    for r in q("SELECT value FROM meta WHERE key LIKE 'joint:web:%' AND key NOT LIKE '%:fail'"):
        try:
            fill_missing(json.loads(r["value"]))
        except Exception as e:
            print("joint fill 실패", type(e).__name__, e, flush=True)


def _compute(names, gprop, geo, k):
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
            data = _ask(ask, g, geo)
            done = {t: {w: v for w, v, p in rows if not p} for t, rows in data.items()}
            # 구글이 막기 직전엔 '대부분 0' 엉터리 표본을 줌 → 가장 큰 검색어도 최근 2년 절반 넘게 0이면 버림
            big = max(done.values(), key=lambda s: sum(s.values()), default={})
            if not big or _zeros([big[w] for w in sorted(big)]) >= 0.5:
                raise trends.TrendsBlocked("엉터리 표본(대부분 0)")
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
        weeks = sorted(ref or {})
        series = {}
        for n in names:
            series[n] = {w: sum((vals.get(t) or {}).get(w, 0) for t in terms[n]) for w in weeks}
        mx = max([v for s in series.values() for v in s.values()] or [1]) or 1
        series = {n: {w: round(v / mx * 100, 2) for w, v in s.items()} for n, s in series.items()}
        out = {"at": dt.date.today().isoformat(), "anchor": anchor, "terms": terms, "geo": geo, "series": series}
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, json.dumps(out, ensure_ascii=False), time.time()))
        x("DELETE FROM meta WHERE key=?", (k + ":fail",))
        if gprop == "web":
            fill_missing(out)
    except Exception as e:
        print("joint:", names, geo, type(e).__name__, e, flush=True)
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k + ":fail", f"{type(e).__name__}: {e}"[:200], time.time()))
    finally:
        _RUN.discard(k)
