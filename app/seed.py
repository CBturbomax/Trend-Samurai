"""저장소에 넣어 둔 키워드·틱톡 과거 추이(seed/ 폴더)를 서버 시작 때 DB에 채운다.

- seed/keywords.txt : 한 줄에 키워드 하나(# 뒤는 메모). DB에 없으면 새로 추가한다.
  변형은 화면에서 기본 체크되는 것, 서브레딧은 이름이 키워드와 똑같은 것만 자동으로 붙인다.
  화면에서 지운 키워드는 다시 만들지 않는다(meta 에 기록).
- seed/tiktok/<키워드>.csv : week,value — TickerTrends 틱톡 활동 지수(주간, 최근 2년).
  Claude 채팅의 MCP로 받아 파일로 넣는다. 파일명은 띄어쓰기를 _ 로.
"""
import json
import threading
import time

from . import config as C
from . import variants, worker
from .db import q, x
from .sources import arctic

SEED = C.ROOT / "seed"


def _keywords():
    f = SEED / "keywords.txt"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        k = line.split("#", 1)[0].strip().lower()
        if k:
            out.append(k)
    return out


def _add_own_subs(kids):
    """이름이 키워드(변형)와 똑같은 서브레딧이 있으면 전용 서브레딧으로 붙인다. 네트워크라 백그라운드에서."""
    for kid in kids:
        terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
        names = {t.replace(" ", "").replace("-", "") for t in terms}
        found = []
        for attempt in range(3):
            try:
                found = [s["name"] for s in arctic.find_subreddits(min(names, key=len))
                         if s["name"].lower() in names]
                break
            except Exception:
                time.sleep(4)
        for s in found:
            x("INSERT OR IGNORE INTO subreddits VALUES(?,?,'own')", (kid, s))
        if found:
            worker.enqueue_keyword(kid)
            worker._add(kid, "discover", 0)
        time.sleep(C.ARCTIC_GAP)


def load():
    new = []
    for name in _keywords():
        if q("SELECT 1 FROM keywords WHERE name=?", (name,)) or q(
                "SELECT 1 FROM meta WHERE key=?", (f"seeded:{name}",)):
            continue
        x("INSERT INTO keywords(name,created_at) VALUES(?,?)", (name, worker.now_iso()))
        kid = q("SELECT id FROM keywords WHERE name=?", (name,))[0]["id"]
        for t, checked in variants.suggest(name):
            if checked:
                x("INSERT OR IGNORE INTO variants VALUES(?,?)", (kid, t))
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"seeded:{name}", "1", time.time()))
        new.append(kid)

    g = SEED / "groups.tsv"   # 카테고리·국가: 아직 분류 안 된 키워드에만
    if g.exists():
        for line in g.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if line.startswith("#") or len(parts) < 3:
                continue
            x("UPDATE keywords SET category=COALESCE(category,?), country=COALESCE(country,?) WHERE name=?",
              (parts[1].strip(), parts[2].strip(), parts[0].strip().lower()))

    j = SEED / "ja.tsv"   # 일본 브랜드의 일본어 검색어: 아직 없는 키워드에만
    if j.exists():
        for line in j.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if line.startswith("#") or len(parts) < 3:
                continue
            r = q("SELECT id FROM keywords WHERE name=?", (parts[0].strip().lower(),))
            if r:
                x("INSERT OR IGNORE INTO meta VALUES(?,?,?)", (f"ja:{r[0]['id']}", json.dumps(
                    {"term": parts[1].strip(), "ko": parts[2].strip()}, ensure_ascii=False), time.time()))

    z = SEED / "zh.tsv"   # 중국어 검색어(더우인 지수): 아직 없는 키워드에만
    if z.exists():
        for line in z.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if line.startswith("#") or len(parts) < 3:
                continue
            r = q("SELECT id FROM keywords WHERE name=?", (parts[0].strip().lower(),))
            if r:
                x("INSERT OR IGNORE INTO meta VALUES(?,?,?)", (f"zh:{r[0]['id']}", json.dumps(
                    {"term": parts[1].strip(), "ko": parts[2].strip()}, ensure_ascii=False), time.time()))

    for r in q("SELECT key FROM meta WHERE key LIKE 'zh:%' AND value LIKE '%石头扫地机%'"):   # 수록 안 된 검색어 → 회사 이름으로
        x("UPDATE meta SET value=? WHERE key=?", (json.dumps({"term": "石头科技", "ko": "스터우커지"}, ensure_ascii=False), r["key"]))

    dy = SEED / "douyin.json"   # 더우인 지수 검색 지수(주간): 중국어 검색어로 키워드를 찾아 넣음. 이미 있는 다 찬 주는 안 건드림
    if dy.exists():
        words = json.loads(dy.read_text(encoding="utf-8"))["words"]
        for r in q("SELECT key, value FROM meta WHERE key LIKE 'zh:%'"):
            rows = words.get(json.loads(r["value"]).get("term"))
            if not rows:
                continue
            kid = int(r["key"][3:])
            full = {h["week"] for h in q("SELECT week FROM trends_w WHERE keyword_id=? AND gprop='douyin' AND geo='CN' AND partial=0", (kid,))}
            rows = [(wk, v) for wk, v in rows if wk not in full]
            if not rows:
                continue
            x("BEGIN")   # 수천 줄을 한 번에(서버 뜨는 시간을 늘리지 않게)
            try:
                for wk, v in rows:
                    x("INSERT OR REPLACE INTO trends_w VALUES(?,?,?,?,?,?,?)", (kid, "douyin", "CN", wk, float(v), 0, "seed"))
                x("COMMIT")
            except Exception:
                x("ROLLBACK")
                raise

    d = SEED / "tiktok"
    if d.exists():
        for f in sorted(d.glob("*.csv")):
            name = f.stem.replace("_", " ").lower()
            r = q("SELECT id FROM keywords WHERE name=?", (name,))
            if not r:
                continue
            rows = [ln.split(",") for ln in f.read_text(encoding="utf-8").split() if "," in ln]
            old = {h["week"]: h["value"] for h in q("SELECT week, value FROM tt_history WHERE keyword_id=?", (r[0]["id"],))}
            for wk, v in rows:
                try:   # 제목 줄·잘못된 줄은 건너뜀(서버 시작이 멈추지 않게)
                    if old.get(wk) == float(v):   # 그대로면 안 씀(쓰면 서버를 올릴 때마다 화면 자료를 다시 계산하게 됨)
                        continue
                    x("INSERT OR REPLACE INTO tt_history VALUES(?,?,?)", (r[0]["id"], wk, float(v)))
                except ValueError:
                    continue

    if new:
        threading.Thread(target=_add_own_subs, args=(new,), daemon=True).start()
