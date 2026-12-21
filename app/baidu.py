"""바이두 지수 자동 수집: 중국어 검색어(seed/zh.tsv · meta zh:{kid})가 있는 키워드만, 주 1번.

- 결과는 trends_w(gprop='baidu', geo='CN', week=월요일)에 넣는다. 값 = 그 주 하루 평균 바이두 지수(0~100 아님, 절대값).
- 쿠키가 없거나 로그인이 풀리면 meta 'baidu:state' 에 이유를 적고 12시간 뒤에 다시 본다(화면·/api/baidu 에 표시).
- 처음엔 2011년부터 전부, 그다음부터는 최근 1년 반만 다시 받아 덮어쓴다(바이두가 지난 값을 고치는 경우 대비).
"""
import datetime as dt
import json
import threading
import time

from .db import q, x
from .sources import baidu as src

EVERY = 6 * 86400        # 키워드마다 이만큼 지나면 다시
GAP = 120                # 키워드 사이 쉬는 시간(초) — 몰아 열면 바이두가 막음(status 10001)
LOCK = threading.Lock()


def _set(key, value):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, value, time.time()))


def state(ok, msg):
    _set("baidu:state", json.dumps({"ok": ok, "msg": msg, "at": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"},
                                   ensure_ascii=False))


def targets():
    out = []
    for r in q("SELECT key, value FROM meta WHERE key LIKE 'zh:%'"):
        try:
            out.append((int(r["key"][3:]), json.loads(r["value"])["term"]))
        except Exception:
            continue
    return out


def fetch_one(kid, term, full=None):
    """키워드 하나 받아서 저장. → 받은 주 수."""
    if full is None:   # 2011년부터 한 번 다 받았으면 그다음부턴 최근 1년 반만
        full = not q("SELECT 1 FROM meta WHERE key=?", (f"baidu_full:{kid}",))
    start = src.START if full else src.last_sunday() - dt.timedelta(days=7 * 78 - 1)
    pts = src.weekly(term, start=start)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    x("BEGIN")
    try:
        for wk, v in pts.items():
            x("INSERT OR REPLACE INTO trends_w VALUES(?,?,?,?,?,?,?)", (kid, "baidu", "CN", wk, v, 0, now))
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    if full:
        _set(f"baidu_full:{kid}", "1")
    _set(f"baidu_at:{kid}", json.dumps({"n": len(pts), "first": min(pts) if pts else None,
                                        "last": max(pts) if pts else None}))
    return len(pts)


def run_once(force=False):
    if not LOCK.acquire(blocking=False):
        return "이미 도는 중"
    try:
        if not src.has_cookie():
            state(False, "쿠키 없음 — Railway 변수 BAIDU_COOKIE 에 바이두 로그인 쿠키(BDUSS)를 넣어야 받을 수 있음")
            return "쿠키 없음"
        pu = q("SELECT value FROM meta WHERE key='baidu:pause_until'")
        if not force and pu and time.time() < float(pu[0]["value"]):   # 막힌 뒤 쉬는 중(서버를 다시 띄워도 지킴)
            return "쉬는 중"
        done, fails = 0, 0
        for kid, term in targets():
            if fails >= 2:   # 연달아 두 번 실패하면 이번 바퀴는 멈춤(바이두를 몰아 두드리지 않게)
                break
            last = q("SELECT updated_at FROM meta WHERE key=?", (f"baidu_at:{kid}",))   # 마지막으로 '받은' 때
            if not force and last and time.time() - last[0]["updated_at"] < EVERY:
                continue
            if q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", (f"baidu_none:{kid}", time.time() - 30 * 86400)):
                continue
            try:
                n = fetch_one(kid, term)
                done += 1
                fails = 0
                state(True, f"정상 — 마지막: 「{term}」 {n}주")
                x("DELETE FROM meta WHERE key IN ('baidu:alerted','baidu:blocks','baidu:pause_until')")
                print(f"baidu: {term} {n}주", flush=True)
            except src.BaiduAuthError as e:
                state(False, f"로그인 안 됨 — {e}. 바이두에 다시 로그인해 BDUSS 쿠키를 새로 넣어야 함")
                print("baidu: 로그인 안 됨", e, flush=True)
                alert_login()
                return "로그인 안 됨"
            except src.BaiduBlocked as e:
                nb = int((q("SELECT value FROM meta WHERE key='baidu:blocks'") or [{"value": "0"}])[0]["value"]) + 1
                hrs = min(24, 6 * 2 ** (nb - 1))   # 6 → 12 → 24시간, 계속 막히면 하루 한 번만 두드림
                _set("baidu:blocks", str(nb))
                _set("baidu:pause_until", str(time.time() + hrs * 3600))
                state(False, f"바이두가 잠깐 막음({nb}번째) — {hrs}시간 쉬고 다시 ({e})")
                print("baidu: 막힘", e, flush=True)
                return "막힘"
            except src.BaiduNoWord as e:
                _set(f"baidu_none:{kid}", str(e))
                print(f"baidu: {term} 수록 안 됨", flush=True)
            except Exception as e:
                state(False, f"「{term}」 실패: {e}")
                print(f"baidu: {term} 실패", e, flush=True)
                fails += 1
            time.sleep(GAP)
        return f"{done}개 받음"
    finally:
        LOCK.release()


def alert_login():
    """쿠키가 풀리면 텔레그램으로 한 번만 알림(다시 정상이 되면 다시 알릴 수 있게 풀림). 기존 값은 그대로 둠."""
    if q("SELECT 1 FROM meta WHERE key='baidu:alerted'"):
        return
    _set("baidu:alerted", "1")
    try:
        from . import tg
        for c in tg.chats():
            tg._call("sendMessage", chat_id=c, text="트렌드 사무라이: 바이두 로그인이 풀렸어요. 바이두 지수에 다시 로그인해서 BDUSS 쿠키를 "
                                                   "Railway 변수 BAIDU_COOKIE 에 새로 넣어 주세요. 이미 받은 값은 그대로 있어요.")
    except Exception as e:
        print("baidu alert 실패", e, flush=True)


def _loop():
    time.sleep(120)   # 서버가 다 뜬 뒤에
    try:   # 이 기능을 넣기 전에 이미 막혔던 기록이 있으면 그때부터 6시간은 쉼
        st = json.loads((q("SELECT value FROM meta WHERE key='baidu:state'") or [{"value": "{}"}])[0]["value"])
        if "10001" in st.get("msg", "") and not q("SELECT 1 FROM meta WHERE key='baidu:pause_until'"):
            at = dt.datetime.fromisoformat(st["at"].rstrip("Z")).replace(tzinfo=dt.timezone.utc).timestamp()
            _set("baidu:blocks", "1")
            _set("baidu:pause_until", str(at + 6 * 3600))
    except Exception as e:
        print("baidu pause 복원 실패", e, flush=True)
    while True:
        try:
            r = run_once()
        except Exception as e:
            r = repr(e)
            print("baidu loop:", e, flush=True)
        time.sleep(12 * 3600 if r in ("쿠키 없음", "로그인 안 됨") else 3600)   # 막힘은 pause_until 이 지킴


def start():
    threading.Thread(target=_loop, daemon=True, name="baidu").start()


def summary():
    st = q("SELECT value FROM meta WHERE key='baidu:state'")
    rows = []
    names = {r["id"]: r["name"] for r in q("SELECT id, name FROM keywords")}
    for kid, term in targets():
        a = q("SELECT COUNT(*) n, MIN(week) a, MAX(week) b FROM trends_w WHERE keyword_id=? AND gprop='baidu'", (kid,))[0]
        none = q("SELECT value FROM meta WHERE key=?", (f"baidu_none:{kid}",))
        rows.append({"keyword": names.get(kid), "term": term, "weeks": a["n"], "first": a["a"], "last": a["b"],
                     "none": none[0]["value"] if none else None})
    return {"cookie": src.has_cookie(), "state": json.loads(st[0]["value"]) if st else None, "keywords": rows}
