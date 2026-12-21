"""DataXAPI(유료, 키 하나·로그인 없음) — 더우인 지수(巨量算数)·샤오홍슈 蒲公英 검색 지수.
키는 Railway 변수 DATAXAPI_KEY. 받은 응답은 그대로 /data/dataxapi/ 에 남겨 같은 걸 두 번 사지 않게 함."""
import datetime as dt
import json
import os
from pathlib import Path

import requests

from . import config as C

BASE = "https://api.dataxapi.com"
RAW = Path(C.DB_PATH).parent / "dataxapi"
PATHS = {"dy": "/v1/douyin/index/keywords/history", "xhs": "/v1/xiaohongshu/pgy/keywords/history"}
MAXP = {"dy": "0.01", "xhs": "0.05"}   # 이 값보다 비싼 호출은 서버가 거절(X-Max-Price)


def key():
    return (os.environ.get("DATAXAPI_KEY") or os.environ.get("DATAXAPI_API_KEY") or "").strip()


def _h(extra=None):
    h = {"Authorization": "Bearer " + key(), "Accept": "application/json"}
    h.update(extra or {})
    return h


def account():
    r = requests.get(BASE + "/v1/account", headers=_h(), timeout=30)
    return {"http": r.status_code, "body": r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:300]}


def catalog(kind):
    cap = {"dy": "douyin.index.keywords.history", "xhs": "xiaohongshu.pgy.keywords.history"}[kind]
    r = requests.get(BASE + "/v1/catalog/capabilities/" + cap, timeout=30)
    try:
        return r.json()
    except Exception:
        return {"http": r.status_code, "text": r.text[:500]}


def history(kind, word, since, until):
    """한 번 부르면 돈이 나감 → 응답을 통째로 파일에 남김."""
    RAW.mkdir(parents=True, exist_ok=True)
    if kind == "xhs":   # 샤오홍슈: 키워드 하나, 기간은 플랫폼이 정함(최근 약 3달) · GET
        body = {"keywords": [word], "since": "", "until": ""}
        r = requests.get(BASE + PATHS[kind], headers=_h({"X-Max-Price": MAXP[kind]}), params={"keyword": word}, timeout=120)
    else:
        body = {"keywords": [word], "since": since + "T00:00:00Z", "until": until + "T00:00:00Z"}
        r = requests.post(BASE + PATHS[kind], headers=_h({"Content-Type": "application/json", "X-Max-Price": MAXP[kind]}),
                          data=json.dumps(body, ensure_ascii=False).encode(), timeout=120)
    try:
        j = r.json()
    except Exception:
        j = {"http": r.status_code, "text": r.text[:500]}
    f = RAW / f"{kind}_{dt.datetime.utcnow():%Y%m%d%H%M%S}.json"
    f.write_text(json.dumps({"req": body, "http": r.status_code, "resp": j}, ensure_ascii=False))
    return f.name, r.status_code, j


def saved():
    return sorted(p.name for p in RAW.glob("*.json")) if RAW.exists() else []


def load(name):
    return json.loads((RAW / name).read_text())


def summary(resp):
    """응답 → 주별 평균(월요일 시작)과 첫·끝 날짜, 고점."""
    out = {}
    dat = (resp or {}).get("data") or {}
    items = dat.get("items") or ([dat["item"]] if dat.get("item") else [])
    for it in items:
        pts = it.get("points") or []
        keys = [k for k in pts[0].keys() if k != "date"] if pts else []
        days = {}
        for p in pts:
            d = (p.get("date") or "")[:10]
            if d:
                days[d] = {k: p.get(k) for k in keys}
        first = {k: min((d for d, v in days.items() if v.get(k) is not None), default=None) for k in keys}
        wk = {}
        for d, v in days.items():
            mon = (dt.date.fromisoformat(d) - dt.timedelta(days=dt.date.fromisoformat(d).weekday())).isoformat()
            for k, x in v.items():
                if x is not None:
                    wk.setdefault(k, {}).setdefault(mon, []).append(x)
        weeks = {k: {w: round(sum(a) / len(a)) for w, a in sorted(m.items())} for k, m in wk.items()}
        peak = {k: max(m.items(), key=lambda kv: kv[1]) if m else None for k, m in weeks.items()}
        out[it.get("keyword")] = {"days": len(days), "first_nonnull": first,
                                 "range": [min(days) if days else None, max(days) if days else None],
                                 "peak_week": peak, "last20_weeks": {k: dict(list(m.items())[-20:]) for k, m in weeks.items()},
                                 "weeks": weeks}
    return out
