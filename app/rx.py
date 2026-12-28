"""조리브(아큐티스)와 바르는 피부약 처방 건수 — 미국 메디케이드(저소득층 공공보험) 분기별, 전부 자동.

- 출처: data.medicaid.gov 'State Drug Utilization Data'(해마다 자료 하나, 키 없음). 주 합계 'XX' 줄만 씀.
- 미국 전체 처방이 아니라 메디케이드 몫만. 주 정부가 바로 내준 처방(FFSU)과 보험사를 거친 처방(MCOU)을 더함.
- 분기가 끝나고 몇 달 뒤에 올라오고 지난 값도 고쳐짐 → 주 1번 2022년부터 전부 다시 받아 덮어씀.
- 해마다 자료 번호가 달라서 목록에서 제목으로 찾음(새해 자료도 저절로 이어짐).
- 첫 값은 seed/other/rx_medicaid.csv (2026-12-28 에 받은 것).
- 매출은 넣지 않음(2026-12-28 사용자 지정).
"""
import csv
import datetime as dt
import re
import time

import requests

from . import config as C
from .db import q, x

BASE = "https://data.medicaid.gov/api/1"
PAGE = "https://data.medicaid.gov/datasets?fulltext=State%20Drug%20Utilization%20Data"
SEED = C.ROOT / "seed" / "other" / "rx_medicaid.csv"
UA = {"User-Agent": "Mozilla/5.0 (compatible; trend-dashboard)"}
FROM = 2022
# 회사 번호 → 약, 약 번호(None 이면 그 회사 번호의 모든 제품)
LABELER = {"80610": ("zoryve", None), "81672": ("vtama", "5051"), "50881": ("opzelura", "0007"), "55724": ("eucrisa", "0211")}
NAMES = {"zoryve": "조리브", "vtama": "브이타마", "opzelura": "옵젤루라", "eucrisa": "유크리사"}
FORMS = {"0430": "폼 0.3%", "0130": "크림 0.3%", "0115": "크림 0.15%", "0105": "크림 0.05%"}   # 조리브 제형


def parse(rows):
    """→ {(약, 제품 번호, '2026-04'): 건수}. 건수가 가려진 줄(suppression)은 0 이 아니라 모르는 값이라 뺌."""
    out = {}
    for r in rows:
        drug, code = LABELER.get(r["labeler_code"], (None, None))
        if not drug or r["state"] != "XX" or r["suppression_used"] == "true" or (code and r["product_code"] != code):
            continue
        k = (drug, r["product_code"], f"{int(r['year'])}-{int(r['quarter']) * 3 - 2:02d}")
        out[k] = out.get(k, 0) + float(r["number_of_prescriptions"])
    return out


def fetch():
    r = requests.get(f"{BASE}/metastore/schemas/dataset/items", params={"show-reference-ids": "false"}, headers=UA, timeout=120)
    r.raise_for_status()
    ids = {}
    for d in r.json():
        m = re.fullmatch(r"State Drug Utilization Data (\d{4})", d["title"].strip())
        if m and int(m[1]) >= FROM:
            ids[int(m[1])] = d["identifier"]
    if FROM not in ids or max(ids) < dt.date.today().year - 1:
        raise ValueError(f"메디케이드 자료 목록이 이상함: {sorted(ids)}")
    out = {}
    for y in sorted(ids):
        r = requests.post(f"{BASE}/datastore/query/{ids[y]}/0", headers=UA, timeout=120, json={"limit": 500, "conditions": [
            {"property": "labeler_code", "value": list(LABELER), "operator": "in"},
            {"property": "state", "value": "XX", "operator": "="}]})
        r.raise_for_status()
        j = r.json()
        if j["count"] > len(j["results"]):
            raise ValueError(f"{y}년 자료가 잘려서 옴({len(j['results'])}/{j['count']})")
        out.update(parse(j["results"]))
        time.sleep(1)
    n = len({k[2] for k in out if k[0] == "zoryve"})
    if n < 16 or {k[0] for k in out} != set(NAMES):   # 2026-12 에 16개 분기(3Q22~2Q26)
        raise ValueError(f"조리브 분기가 {n}개뿐 — 형식이 바뀌었을 수 있음")
    return out


def _save(vals, replace=True):
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    for (drug, code, m), v in vals.items():
        x(f"{verb} INTO other_monthly VALUES(?,?,?,0,?)", (f"rx:{drug}:{code}", m, v, time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())))


def init():
    with SEED.open(encoding="utf-8") as fh:   # 서버가 더 새로 받은 값은 덮지 않음
        _save({(r["drug"], r["code"], r["quarter"]): float(r["n"]) for r in csv.DictReader(fh)}, replace=False)


def _meta(key, value):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, value, time.time()))


def refresh():
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    try:
        vals = fetch()
        _save(vals)
        _meta("other:rx_skin:ok", now)
        _meta("other:rx_skin:err", "")
        return {"ok": True, "rows": len(vals), "latest": max(k[2] for k in vals)}
    except Exception as e:
        _meta("other:rx_skin:err", f"{now}|{type(e).__name__}: {e}"[:300])
        return {"ok": False, "error": str(e)[:200]}


def data():
    drugs, forms = {n: {} for n in NAMES.values()}, {}
    for r in q("SELECT metric, month, value FROM other_monthly WHERE metric LIKE 'rx:%' ORDER BY month"):
        _, drug, code = r["metric"].split(":")
        t = drugs[NAMES[drug]]
        t[r["month"]] = t.get(r["month"], 0) + r["value"]
        if drug == "zoryve":
            forms.setdefault(FORMS.get(code, "기타 제형"), {})
            f = forms[FORMS.get(code, "기타 제형")]
            f[r["month"]] = f.get(r["month"], 0) + r["value"]
    order = [*FORMS.values(), "기타 제형"]
    got = {k: (q("SELECT value FROM meta WHERE key=?", (f"other:rx_skin:{k}",)) or [{"value": ""}])[0]["value"] for k in ("ok", "err")}
    return {"quarters": sorted({m for t in drugs.values() for m in t}), "drugs": drugs, "forms": {k: forms[k] for k in order if k in forms},
            "updated": got["ok"], "error": got["err"], "source": PAGE}
