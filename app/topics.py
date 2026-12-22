"""구글 '주제': 표기·언어가 달라도 같은 브랜드를 찾은 검색을 다 합친 것(구글 트렌드 화면에서 '주제'로 고르는 것).

1) 키워드마다 구글 트렌드 검색창이 내놓는 주제 후보를 한 번 받아 topics 표에 저장(값 요청과 다른 가벼운 주소).
2) 이름·종류가 맞는 주제를 고름: 사람이 확인한 목록 seed/topics.json 이 먼저.
"""
import json
import threading
import time

from .db import q, x
from .sources import trends

FIRST = ["medicube", "la roche posay", "beauty of joseon"]
GAP = 8


def init():
    x("CREATE TABLE IF NOT EXISTS topics(name TEXT PRIMARY KEY, cands TEXT, at REAL)")


def _order():
    ns = [r["name"] for r in q("SELECT k.name FROM keywords k LEFT JOIN krank r ON r.keyword_id=k.id ORDER BY IFNULL(r.rank,9999), k.id")]
    grp = [n for r in q("SELECT data FROM joint_req WHERE geo='WW' ORDER BY id") for n in json.loads(r["data"])["series"]]
    med = [n for r in q("SELECT data FROM joint_req WHERE geo='WW'") for n in [list(json.loads(r["data"])["series"])] if "medicube" in n for n in n]
    return [n for n in dict.fromkeys(FIRST + med + grp + ns) if n in set(ns)]


def _loop():
    while True:
        try:
            have = {r["name"] for r in q("SELECT name FROM topics")}
            todo = [n for n in _order() if n not in have]
            for n in todo:
                t = q("SELECT v.term FROM variants v JOIN keywords k ON k.id=v.keyword_id WHERE k.name=? ORDER BY v.rowid LIMIT 1", (n,))
                c = trends.suggest(t[0]["term"] if t else n)
                x("INSERT OR REPLACE INTO topics VALUES(?,?,?)", (n, json.dumps(c, ensure_ascii=False), time.time()))
                time.sleep(GAP)
            time.sleep(120)
        except Exception as e:
            print("topics:", type(e).__name__, e, flush=True)
            time.sleep(1800)


def start():
    init()
    threading.Thread(target=_loop, daemon=True, name="topics").start()


def cands():
    return {r["name"]: [[t["mid"], t["title"], t["type"]] for t in json.loads(r["cands"])] for r in q("SELECT name, cands FROM topics ORDER BY name")}
