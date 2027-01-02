"""작업 큐. 워커 1개가 순서대로 처리: ① 월별 총계 → ② 구글 트렌드 → ③ 언급 검색(최신 달부터)."""
import json
import datetime as dt
import hashlib
import threading
import re
import time

from . import autotune, joint, topics
from . import config as C
from .db import q, x
from .sources import arctic, momentum, pinterest, pullpush, tiktok, trends, youtube, youtube_web

state = {"current": None, "cooldown_until": 0.0, "streak": 0, "next_ok": 0.0,
         "sub_streak": {}, "note": "", "pp_next": 0.0, "pp_streak": 0}
ACTIVE = "('queued','running','hold')"


# ── 날짜 도우미 ─────────────────────────────────────────
def today():
    return dt.datetime.now(dt.timezone.utc).date()


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def all_months():
    out, d, t = [], dt.date.fromisoformat(C.START_DATE), today()
    while (d.year, d.month) <= (t.year, t.month):
        out.append(f"{d.year}-{d.month:02d}")
        d = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


def month_bounds(m):
    y, mo = int(m[:4]), int(m[5:7])
    return f"{y}-{mo:02d}-01", dt.date(y + (mo == 12), mo % 12 + 1, 1).isoformat()


# ── 대기열에 넣기 ────────────────────────────────────────
def _add(kid, kind, priority, **kw):
    cols = ["sub", "term", "month", "start", "end", "gprop", "geo"]
    where = " AND ".join(f"IFNULL({c},'')=?" for c in cols)
    vals = [kw.get(c) or "" for c in cols]
    own = "" if kind in ("mention", "scan") else f" AND keyword_id={int(kid)}"
    if q(f"SELECT 1 FROM jobs WHERE kind=? AND status IN {ACTIVE} AND {where}{own} LIMIT 1", [kind] + vals):
        return
    if kind in ("yt", "mention", "trends", "discover", "totals") and _is_new(kid):
        priority -= 10   # 새로 추가한 키워드(24시간 안)는 대기열 맨 앞으로
    x(f"INSERT INTO jobs(keyword_id,kind,priority,{','.join(cols)}) VALUES(?,?,?,?,?,?,?,?,?,?)",
      [kid, kind, priority] + [kw.get(c) for c in cols])


def _is_new(kid):
    r = q("SELECT created_at FROM keywords WHERE id=?", (kid,))
    if not r or not r[0]["created_at"]:
        return False
    try:
        t = dt.datetime.fromisoformat(r[0]["created_at"])
        t = t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
        return dt.datetime.now(dt.timezone.utc) - t < dt.timedelta(hours=6)
    except ValueError:
        return False


# 구글 트렌드 순서: 모든 키워드의 '구글·미국'을 먼저, 그다음 유튜브·미국, 전세계 순
TREND_PRIO = {("web", "WW"): 1, ("youtube", "WW"): 2, ("web", "US"): 3, ("youtube", "US"): 4}   # 전세계 먼저


def reddit_terms(kid):
    """레딧 언급 검색어 = 표기(variants) + 레딧 전용 추가 검색어(meta rterms:<kid>).
    레딧 전용은 유튜브·구글엔 안 씀(예: 'rhode'는 레딧 뷰티 커뮤니티에선 브랜드지만 유튜브에선 로드아일랜드가 섞임)."""
    import json
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))]
    r = q("SELECT value FROM meta WHERE key=?", (f"rterms:{kid}",))
    extra = json.loads(r[0]["value"]) if r else []
    out, seen = [], set()
    for t in dict.fromkeys(extra + terms):   # 띄어쓰기·하이픈만 다른 표기는 하나만(본문 검색이라 중복 요청만 늘어남)
        n = t.replace(" ", "").replace("-", "").replace("'", "")
        if n in seen:
            continue
        seen.add(n)
        out.append(t)
    # 다른 검색어를 통째로 품은 검색어는 뺌('rhode skin'은 'rhode'에 이미 들어가 있어 더하면 두 번 셈)
    def toks(t):
        return " ".join(re.findall(r"[a-z0-9]+", t.lower())) if t.isascii() else t.lower()
    uniq, seen2 = [], set()
    for t in out:   # 'dr melaxin'·'dr.melaxin'처럼 단어가 같은 표기는 하나만(전엔 서로를 품었다고 둘 다 지워 검색어가 0개가 됨)
        if toks(t) not in seen2:
            seen2.add(toks(t))
            uniq.append(t)
    return [t for t in uniq if not any(len(toks(u)) < len(toks(t)) and (p := _pat(u)) and p.search(t.lower()) for u in uniq)]


def covered(rows):
    """(term, month) → 그 달을 조각 창(쪼갠 표시 제외)이 다 덮었는지."""
    days = {}
    for r in rows:
        if r["status"] == "split" or not r["start"] or not r["end"]:
            continue
        m = r["start"][:7]
        d = (dt.date.fromisoformat(r["end"]) - dt.date.fromisoformat(r["start"])).days
        days[(r["term"], m)] = days.get((r["term"], m), 0) + d
    out = set()
    for (t, m), d in days.items():
        a, b = month_bounds(m)
        if d >= (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days:
            out.add((t, m))
    return out


def _heal(sub, term):
    rows = q("SELECT term,start,end,status FROM mention_windows WHERE sub=? AND term=?", (sub, term))
    cov = covered(rows)
    busy = {r["month"] for r in q(f"SELECT DISTINCT month FROM jobs WHERE kind='mention' AND sub=? AND term=? AND status IN {ACTIVE}", (sub, term))}
    busy |= {r["start"][:7] for r in q(f"SELECT start FROM jobs WHERE kind IN ('mention') AND sub=? AND term=? AND status IN {ACTIVE}", (sub, term)) if r["start"]}
    for m in {r["start"][:7] for r in rows} - {mm for _, mm in cov} - busy:
        x("DELETE FROM mention_windows WHERE sub=? AND term=? AND substr(start,1,7)=?", (sub, term, m))


def last_done_week():
    """구글 트렌드 주(일요일 시작) 중 다 끝난 마지막 주의 시작일."""
    t = today()
    sun = t - dt.timedelta(days=(t.weekday() + 1) % 7)   # 이번 주 일요일
    return (sun - dt.timedelta(days=7)).isoformat()


def enqueue_keyword(kid, refresh=False, daily=False):
    try:
        _enqueue_keyword(kid, refresh, daily)
    except Exception:
        try:   # 중간에 실패하면 트랜잭션이 열린 채 남아 DB 쓰기 잠금을 계속 쥐고 있게 됨 → 반드시 되돌림
            x("ROLLBACK")
        except Exception:
            pass
        raise


def _enqueue_keyword(kid, refresh=False, daily=False):
    subs = q("SELECT name,kind FROM subreddits WHERE keyword_id=?", (kid,))
    full = bool(q("SELECT 1 FROM meta WHERE key=?", (f"full:{kid}",)))   # 과거(2019~)까지 받기로 고른 키워드
    yt_from = C.START_DATE[:7] if full else C.YT_WEB_START
    x("BEGIN")
    # 최근 20시간 안에 받은 것은 다시 받지 않음(재시작할 때마다 구글 트렌드를 두드리면 429가 남)
    fresh = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=20)).isoformat(timespec="seconds")
    for s in subs:
        if s["kind"] == "own" and not q(
                "SELECT 1 FROM sub_monthly WHERE sub=? AND updated_at>? LIMIT 1", (s["name"], fresh)):
            _add(kid, "totals", 0, sub=s["name"])
    # 구글은 이 서버(Railway)에서 하루 수십 건만 받아 줌(12/11~ 실측) → 꼭 필요한 것만:
    #  전세계 주간(구글·유튜브) = 새 주가 끝나 그 주 값이 아직 확정으로 없을 때만(주 1번),
    #  미국 주간·쇼핑 = 28일, 월별(2019~) = 90일. (예전: 전세계 5일·미국 14일·월별 30일 → 하루 약 150건 필요, 줄이 영영 안 줄었음)
    def ago(days):
        return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat(timespec="seconds")
    for gprop, geo in C.TRENDS_COMBOS:
        g, r = gprop or "web", geo or "WW"
        if not q("SELECT 1 FROM trends WHERE batch=? AND updated_at>? LIMIT 1", (f"{kid}:{g}:{r}", ago(90))) \
                and not _trends_none(kid, g, r, "M"):
            _add(kid, "trends", 6, gprop=g, geo=r)
        if r == "WW":   # 지난주(끝난 주) 값이 확정으로 들어와 있으면 안 받음. 혹시 몰라 14일 넘으면 다시
            fin = q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=? AND week=? AND partial=0 AND updated_at>? LIMIT 1",
                    (kid, g, r, last_done_week(), ago(14)))
            need = not fin
        else:
            need = not q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=? AND updated_at>? LIMIT 1", (kid, g, r, ago(28)))
        if need and not _trends_none(kid, g, r, "W"):
            _add(kid, "trends", {"web": 0, "youtube": 1}[g] if r == "WW" else 3, gprop=g, geo=r, month="W")
    # 구글 쇼핑 검색(전세계, 주간): 구매 의도에 가까운 검색
    if not q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop='froogle' AND geo='WW' AND updated_at>? LIMIT 1", (kid, ago(28))) \
            and not _trends_none(kid, "froogle", "WW", "W"):
        _add(kid, "trends", 4, gprop="froogle", geo="WW", month="W")
    # 아마존 미국 검색량(Momentum 무료 도구, 월별): 지난달 값이 아직 없을 때만(보통 월초에 올라옴) 하루 한 번 확인. 받으면 다음 달까지 안 봄
    lm = q("SELECT MAX(week) w FROM trends_w WHERE keyword_id=? AND gprop='amazon'", (kid,))[0]["w"]
    pm = (today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m-01")
    if (not lm or lm < pm) and not q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", (f"amz_try:{kid}", time.time() - 86400)) \
            and not q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", (f"amz_none:{kid}", time.time() - 7 * 86400)):
        _add(kid, "amz", 2, gprop="amazon", geo="US", month="M")
    # 일본 브랜드: 일본에서 일본어로 검색한 구글·유튜브 주간(6일 안에 받은 게 없으면)
    if q("SELECT 1 FROM meta WHERE key=?", (f"ja:{kid}",)):
        wk = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=6)).isoformat(timespec="seconds")
        for g in ("web", "youtube"):
            if not q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop=? AND geo='JP' AND updated_at>? LIMIT 1", (kid, g, wk)):
                _add(kid, "trends", 1, gprop=g, geo="JP", month="W")
    # 핀터레스트 주간(나라별, 최근 2년): 6일 안에 받은 게 없으면 다시(미국 먼저)
    wk = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=6)).isoformat(timespec="seconds")
    us_none = q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", (f"pin_none:{kid}:US", time.time() - 7 * 86400))
    for i, cc in enumerate(PIN_GEOS):
        if us_none and cc != "US":   # 미국에도 없는 검색어면 다른 나라도 거의 없음 → 헛요청으로 줄이 막히지 않게 건너뜀
            continue
        if not q("SELECT 1 FROM trends_w WHERE keyword_id=? AND gprop='pinterest' AND geo=? AND updated_at>? LIMIT 1", (kid, cc, wk)) \
                and not q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", (f"pin_none:{kid}:{cc}", time.time() - 86400)):
            _add(kid, "pin", 0 if cc == "US" else 1, gprop="pinterest", geo=cc, month="W")
    done = {(r["kind"], r["month"]) for r in q(
        "SELECT kind, month FROM global_months WHERE keyword_id=? AND status='done'", (kid,))}
    for m in reversed(all_months() if C.PULLPUSH_ENABLED else []):
        for kind in ("comment", "submission"):
            if (kind, m) not in done:
                _add(kid, "global", 2, term=kind, month=m)
    # 키워드가 언급되는 다른 서브레딧 자동 찾기: 일주일에 한 번
    d = q("SELECT updated_at FROM meta WHERE key=?", (f"disc_{kid}",))
    seeds = len(subs) or q("SELECT 1 FROM candidates WHERE keyword_id=? LIMIT 1", (kid,))
    if C.AUTO_DISCOVER and seeds and (not d or time.time() - d[0]["updated_at"] > 7 * 86400):
        _add(kid, "discover", 4 if any(s["kind"] == "mention" for s in subs) else 1)
    # 틱톡: 오늘 기록이 없으면 받음
    # 틱톡 해시태그 일일 기록은 하지 않음(과거 추이는 TickerTrends 자료만)
    if True:
        t0 = today()
        if yt_key():   # 공식 API: 지난 해는 1년 단위, 올해는 월 단위
            wins = [(f"{y}-01-01", f"{y + 1}-01-01") for y in range(int(C.START_DATE[:4]), t0.year)]
            wins += [month_bounds(f"{t0.year}-{mo:02d}") for mo in range(1, t0.month + 1)]
        else:          # 키 없는 방식: 전부 월 단위, 최신 달부터
            wins = [month_bounds(m) for m in reversed(all_months()) if m >= yt_from]
        if refresh:  # 덜 끝난 기간(이번 달 등)은 다시 받음
            if yt_key():
                x("DELETE FROM yt_windows WHERE keyword_id=? AND status='open'", (kid,))
            else:  # 조회수는 계속 늘므로 최근 3개월 + 가장 오래전에 받은 6개 달을 매일 다시 받음
                recent = all_months()[-2:]   # 오래된 달은 유튜브가 영상을 숨겨 다시 받아도 줄기만 함 → 지난 달·이번 달만(그 뒤엔 그 값으로 고정)
                old = []
                for m in set(recent + old):   # 지우지 않고 예전과 같은 깊이로 다시 받음(얕게 받아 숫자가 들쭉날쭉하던 것)
                    w = q("SELECT start, end, capped, n, updated_at FROM yt_windows WHERE keyword_id=? AND substr(start,1,7)=?", (kid, m))
                    # 매일 도는 때: 이번 달은 12시간마다(refresh_current) 이미 받고, 끝난 지난달은 사흘에 한 번이면 충분(12/22)
                    if w and (not daily or (w[0]["updated_at"] or "") < ago(0.45 if m == recent[-1] else 3)):
                        gp = None   # 얕게만(영상 목록·조회수용)
                        _add(kid, "yt", 4, month=m, start=w[0]["start"], end=w[0]["end"], **({"gprop": gp} if gp else {}))
        have = {(r["start"], r["end"]) for r in q("SELECT start, end FROM yt_windows WHERE keyword_id=?", (kid,))}
        for a, b in wins:
            if (a, b) not in have:
                _add(kid, "yt", 2, month=a[:7], start=a, end=b)
        yt_equalize(kid)
        # 유튜브 댓글 수는 수집하지 않음(정확도 낮음)
    cur = all_months()[-1]
    for s in subs:
        if s["kind"] != "mention":
            continue
        noc = bool(q("SELECT 1 FROM meta WHERE key IN (?,?)", (f"nocomment:{s['name']}", f"nocomment:{s['name'].lower()}",)))
        comment_from = all_months()[0 if full else -C.COMMENT_MONTHS]
        rt = reddit_terms(kid)
        cm_on = C.MENTION_COMMENTS or bool(q("SELECT 1 FROM keywords WHERE id=? AND name IN (%s)" % ",".join("?" * len(C.COMMENT_KEYWORDS)), (kid, *C.COMMENT_KEYWORDS)))
        bulk = _bulk(s["name"])
        if bulk:   # 검색이 막혀 통째로 받는 커뮤니티: 글은 달별 받기 작업으로
            enqueue_scans(s["name"], kid, 2)
        for t in ([] if bulk else rt) + ([] if noc or not cm_on else [CPFX + t for t in rt[:1]]):   # 댓글은 대표 검색어 하나만(느려서 — 제품명까지 하면 몇 배)   # 글 제목 + 댓글 본문(안 되는 곳은 뺌)
            if refresh:  # 진행 중이던 달은 지우고 다시 셈
                redo = {r["m"] for r in q(
                    "SELECT DISTINCT substr(start,1,7) m FROM mention_windows "
                    "WHERE sub=? AND term=? AND status='open'", (s["name"], t))} | {cur}
                if daily and not t.startswith(CPFX):   # 이번 달·지난달 글은 refresh_current 가 6시간마다 다시 셈 → 매일 지우고 또 세지 않음(12/22)
                    redo -= set(all_months()[-2:])
                for m in redo:
                    x("DELETE FROM mention_windows WHERE sub=? AND term=? AND substr(start,1,7)=?",
                      (s["name"], t, m))
            _heal(s["name"], t)   # 쪼갠 뒤 조각이 사라져 '빈 달'이 된 곳은 지우고 다시 받음
            have = {r["start"] for r in q(
                "SELECT start FROM mention_windows WHERE sub=? AND term=?", (s["name"], t))}
            years = {}
            for m in all_months():
                if full or m >= C.MENTION_POST_START:   # 기본은 최근 몇 년만(속도). '과거까지 받기'를 고르면 2019년부터
                    years.setdefault(m[:4], []).append(m)
            if t.startswith(CPFX):   # 댓글: 달 단위로만(긴 창은 거의 늘 시간 초과 → 쪼개느라 몇 시간씩 허비, 실측)
                for m in reversed([m for m in all_months() if m >= comment_from and month_bounds(m)[0] not in have]):
                    a, b = month_bounds(m)
                    _add(kid, "mention", 5, sub=s["name"], term=t, month=m, start=a, end=b)
                continue
            # 글: 통째로 빈 해들이 이어져 있으면 한 번에 묻고(100건씩 이어 받아 달별로 나눔) — 키워드·커뮤니티당 요청 1~몇 번
            full_years = [y for y in sorted(years) if not t.startswith(CPFX) and len(years[y]) > 1
                          and all(month_bounds(m)[0] not in have for m in years[y])]
            if C.MENTION_MULTIYEAR and len(full_years) > 1 and [int(y) for y in full_years] == list(range(int(full_years[0]), int(full_years[-1]) + 1)):
                _add(kid, "mention", 2, sub=s["name"], term=t, month=f"{full_years[-1]}-12",
                     start=f"{full_years[0]}-01-01", end=f"{int(full_years[-1]) + 1}-01-01")
                years = {y: v for y, v in years.items() if y not in full_years}
            for y in sorted(years, reverse=True):
                missing = [m for m in years[y] if month_bounds(m)[0] not in have]
                if not t.startswith(CPFX) and len(missing) == len(years[y]) and len(missing) > 1:   # 글은 해 단위로 먼저(댓글은 무거워 달 단위)
                    _add(kid, "mention", 2, sub=s["name"], term=t, month=f"{y}-12",
                         start=f"{y}-01-01", end=f"{int(y) + 1}-01-01")
                elif t.startswith(CPFX):   # 댓글: 빈 달이 이어진 구간을 한 번에(최대 12개월)
                    run = [m for m in missing if m >= comment_from]
                    if len(run) > 1 and all(run[i + 1] == all_months()[all_months().index(run[i]) + 1] for i in range(len(run) - 1)):
                        _add(kid, "mention", 5, sub=s["name"], term=t, month=run[-1],
                             start=month_bounds(run[0])[0], end=month_bounds(run[-1])[1])
                        continue
                    for m in reversed(run):
                        a, b = month_bounds(m)
                        _add(kid, "mention", 5, sub=s["name"], term=t, month=m, start=a, end=b)
                else:
                    for m in reversed(missing):
                        if t.startswith(CPFX) and m < comment_from:   # 댓글은 최근 COMMENT_MONTHS개월만
                            continue
                        a, b = month_bounds(m)
                        _add(kid, "mention", 5 if t.startswith(CPFX) else 3,   # 댓글은 글 검색이 다 끝난 뒤
                             sub=s["name"], term=t, month=m, start=a, end=b)
    if refresh:
        x("UPDATE jobs SET next_at=0 WHERE status='hold'")
    x("COMMIT")


def refresh_current():
    """6시간마다: 이번 달 레딧 언급을 다시 셈(하루 한 번이면 월초엔 0으로 오래 남음).
    키워드 전체를 다시 큐에 넣지 않고(다른 작업과 겹쳐 조용히 실패하던 것) 오래된 이번 달 창만 골라 바로 다시 받음."""
    cur = all_months()[-1]
    a, b = month_bounds(cur)
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).isoformat(timespec="seconds")
    prev = all_months()[-2]
    pa, pb = month_bounds(prev)
    rows = q("SELECT DISTINCT w.sub, w.term, s.keyword_id, substr(w.start,1,7) m FROM mention_windows w JOIN subreddits s "
             "ON lower(s.name)=lower(w.sub) AND s.kind='mention' "
             "WHERE ((substr(w.start,1,7)=? AND w.updated_at<?) OR (substr(w.start,1,7)=? AND w.status='open')) "
             "AND w.term NOT LIKE 'c:%' "
             "AND lower(w.sub) NOT IN (SELECT substr(key,6) FROM meta WHERE key LIKE 'bulk:%')", (cur, old, prev))   # 지난달이 아직 '진행 중'으로 남은 것도 마저 셈
    for r in rows:   # 예전 숫자는 지우지 않고 둔 채 다시 셈(새로 세는 데 실패해도 차트에 빈칸이 안 생기게 — 성공하면 같은 창을 덮어씀)
        ma, mb = (a, b) if r["m"] == cur else (pa, pb)
        _add(r["keyword_id"], "mention", 3, sub=r["sub"], term=r["term"], month=r["m"], start=ma, end=mb)
    # 이번 달 창이 아예 없는 (sub, 검색어)도 채움
    for s_ in q("SELECT keyword_id, name FROM subreddits WHERE kind='mention'"):
        if _bulk(s_["name"]):
            enqueue_scans(s_["name"], s_["keyword_id"], 2)
            continue
        for t in reddit_terms(s_["keyword_id"]):
            if not q("SELECT 1 FROM mention_windows WHERE lower(sub)=lower(?) AND term=? AND substr(start,1,7)=? LIMIT 1", (s_["name"], t, cur)):
                _add(s_["keyword_id"], "mention", 3, sub=s_["name"], term=t, month=cur, start=a, end=b)
    # 유튜브 이번 달도 6시간마다(하루 한 번이면 월초에 0으로 오래 남음)
    old6 = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=11)).isoformat(timespec="seconds")   # 12시간마다(6시간마다는 유튜브 줄이 이것만 하느라 밀림)
    ny = 0
    if not yt_key():
        for k in q("SELECT id FROM keywords"):
            w = q("SELECT updated_at FROM yt_windows WHERE keyword_id=? AND start=?", (k["id"], a))
            if not w or (w[0]["updated_at"] or "") < old6:
                _add(k["id"], "yt", 3, month=cur, start=a, end=b)
                ny += 1
    x("INSERT OR REPLACE INTO meta VALUES('refresh_current',?,?)", (f"{len(rows)} 창 다시 · 유튜브 {ny}", time.time()))


def daily_refresh():
    """매일 전체 다시 넣기. 키워드 하나가 실패해도(잠김 등) 나머지는 계속, 실패한 것은 잠깐 뒤 3번까지 다시."""
    ok, bad = 0, []
    for k in q("SELECT id FROM keywords"):
        for i in range(3):
            try:
                enqueue_keyword(k["id"], refresh=True, daily=True)
                ok += 1
                break
            except Exception as e:
                if i == 2:
                    bad.append(k["id"])
                    print(f"daily_refresh: 키워드 {k['id']} 실패 — {e!r}", flush=True)
                else:
                    time.sleep(5 * (i + 1))
    msg = f"{ok}개 넣음" + (f" · 실패 {len(bad)}개 {bad[:20]}" if bad else "")
    print(f"daily_refresh: {msg}", flush=True)
    try:
        x("INSERT OR REPLACE INTO meta VALUES('daily_refresh',?,?)", (msg, time.time()))
    except Exception:
        pass


# ── arctic-shift 호출: 간격 지키기 + 실패 시 대기 ─────────────
_cstate = {"cooldown_until": 0.0, "streak": 0, "next_ok": 0.0}   # 댓글 전용 줄의 대기 상태(글 줄과 따로)
_sstate = {"cooldown_until": 0.0, "streak": 0, "next_ok": 0.0}   # 통째 받기 전용 줄
_tstate = {"cooldown_until": 0.0, "streak": 0, "next_ok": 0.0}   # 전용 커뮤니티 총계 줄


# 서버 장애: 모든 줄에서 5xx·연결 오류만 이어지면 레딧 작업을 통째로 멈추고 5분마다 한 번만 물어봄.
# (전에는 장애 동안 작업마다 실패 횟수가 쌓여 멀쩡한 커뮤니티 수백 건이 '보류'로 넘어갔음)
DOWN_AFTER, DOWN_PROBE = 15, 300
OUT_MSG = "레딧 기록 서버 장애 — 살아나면 자동으로 이어서"
_out = {"n": 0, "down": 0.0, "next": 0.0}
_olock = threading.Lock()


def outage_left():
    """장애 중이면 다음 확인까지 남은 초, 아니면 0."""
    return max(0.0, _out["next"] - time.time()) if _out["down"] else 0.0


def _out_gate():
    with _olock:
        if _out["down"]:
            if time.time() < _out["next"]:
                raise arctic.Outage(OUT_MSG)
            _out["next"] = time.time() + DOWN_PROBE   # 이 요청 하나로 확인, 나머지 줄은 계속 쉼


def _out_note(bad):
    """bad: 5xx·연결 오류였나. 장애로 판단되면 Outage."""
    with _olock:
        if bad:
            _out["n"] += 1
            if not _out["down"] and _out["n"] < DOWN_AFTER:
                return
            if not _out["down"]:
                _out["down"] = time.time()
                autotune.note("레딧 기록 서버 장애 → 레딧만 멈추고 5분마다 확인")
                print("arctic: 서버 장애, 5분마다 확인", flush=True)
            _out["next"] = time.time() + DOWN_PROBE
            raise arctic.Outage(OUT_MSG)
        was, _out["down"], _out["n"] = _out["down"], 0.0, 0
    if was:
        n = revive()
        autotune.note(f"레딧 기록 서버 복구({(time.time() - was) / 60:.0f}분 만) → 보류 {n}건 다시")
        print(f"arctic: 복구, 보류 {n}건 다시", flush=True)


def revive():
    """보류된 레딧 작업과, 서버·DB 사정으로 멈춘 작업을 다시 대기로."""
    n = x("UPDATE jobs SET status='queued', next_at=0, tries=0 WHERE status='hold' AND kind IN ('mention','totals')").rowcount
    n += x("UPDATE jobs SET status='queued', next_at=0, tries=0 WHERE status='failed' AND "
           "(msg LIKE '%database is locked%' OR msg LIKE 'HTTP 4__%' OR msg LIKE 'HTTP 5__%' OR msg LIKE '%연결 오류%')").rowcount
    x("UPDATE jobs SET next_at=0, tries=0 WHERE status='queued' AND next_at>0 AND kind IN ('mention','totals','scan','ipscan') AND (msg LIKE 'HTTP 5__%' OR msg LIKE '연결 오류%')")   # 장애 중에 뒤로 미뤄진 것도 바로
    state["sub_streak"].clear()
    return n


def call(fn, *a):
    name = threading.current_thread().name
    st = _cstate if name == "worker-redditc" else _sstate if name == "worker-reddits" else _tstate if name == "worker-reddtot" else state   # 줄마다 따로 대기(한 줄이 느려도 나머지는 계속)
    return _call(st, fn, *a)


def _call(state, fn, *a):
    wait = max(state["cooldown_until"], state["next_ok"]) - time.time()
    if wait > 0:
        time.sleep(wait)
    _out_gate()
    try:
        r = fn(*a)
        autotune.record("arctic", True)
        _out_note(False)
        state["streak"] = 0
        state["next_ok"] = time.time() + C.ARCTIC_GAP
        return r
    except arctic.SlowDown as e:
        autotune.record("arctic", False)
        # 422는 1초 안에 거절되는 가벼운 응답. 실측상 2초 뒤 바로 다시 보내는 편이 훨씬 잘 됨.
        # 그래도 계속 실패하면 15초→30초→…최대 10분으로 늘림.
        state["streak"] += 1
        n = state["streak"] - C.BACKOFF_FREE
        w = e.wait or (C.FAST_RETRY if n <= 0 else min(C.BACKOFF_START * 2 ** (n - 1), C.BACKOFF_MAX))
        state["cooldown_until"] = time.time() + w
        state["next_ok"] = 0
        _out_note(isinstance(e, arctic.ServerDown))
        raise
    except arctic.BadRequest:   # 제대로 된 거절 = 서버는 살아 있음
        _out_note(False)
        raise


def _set(job, status, msg="", next_at=0.0, tries=None):
    if status == "hold" and job.get("kind") in ("mention", "totals") and (_out["n"] >= 3 or msg.startswith(("HTTP 5", "연결 오류"))):   # 서버 쪽 오류 → 커뮤니티 탓으로 보류하지 않고 시간만 미룸
        status = "queued"
    x("UPDATE jobs SET status=?, msg=?, next_at=?, tries=? WHERE id=?",
      (status, msg, next_at, job["tries"] if tries is None else tries, job["id"]))


def _save_window(job, start, end, count, status):
    x("INSERT OR REPLACE INTO mention_windows VALUES(?,?,?,?,?,?,?)",
      (job["sub"], job["term"], start, end, count, status, now_iso()))


def _split(job, why):
    a, b = dt.date.fromisoformat(job["start"]), dt.date.fromisoformat(job["end"])
    mid = (a + dt.timedelta(days=(b - a).days // 2)).isoformat()
    _save_window(job, job["start"], job["end"], None, "split")
    for s, e in ((job["start"], mid), (mid, job["end"])):
        _add(job["keyword_id"], "mention", (min(5, job.get("priority") or 5) if job["term"].startswith(CPFX) else min(3, job.get("priority") or 3)), sub=job["sub"], term=job["term"],   # 앞당겨 둔 글 작업은 쪼개도 우선순위 유지(댓글은 느려서 뒤로)
             month=job["month"], start=s, end=e)
    _set(job, "done", why)


CPFX = "c:"   # 댓글 본문 검색어 표시
MAX_PAGES = 15   # 여러 달짜리 요청에서 이어 받는 최대 횟수(1500건)


def _split_years(job):
    for y in range(int(job["start"][:4]), int(job["end"][:4])):
        a, b = f"{y}-01-01", f"{y + 1}-01-01"
        if job["start"] > a:
            a = job["start"]
        _add(job["keyword_id"], "mention", 5 if job["term"].startswith(CPFX) else 2, sub=job["sub"], term=job["term"],
             month=f"{y}-12", start=a, end=min(b, job["end"]))


def _search_retry(job, after, before, n=6):
    """이어 받는 도중 한 장이 막혀도 그 장만 다시(전엔 처음부터 다시 받아 긴 기간은 거의 안 끝났음)."""
    for i in range(n):
        try:
            return _search(job, after, before)
        except arctic.SlowDown:
            if i == n - 1:
                raise


def _search(job, after, before):
    t = job["term"]
    if t.startswith(CPFX):
        return call(arctic.search_comments, job["sub"], t[len(CPFX):], after, before)
    return call(arctic.search_posts, job["sub"], t, after, before, "title" if job["sub"].lower() in C.GIANT_SUBS else C.MENTION_FIELD)   # 거대 커뮤니티는 제목만, 나머지는 제목+본문


# ── 검색이 막힌 커뮤니티: 그 달 글을 통째로 받아 모든 키워드를 한 번에 직접 셈 ──
SCAN_MAX_MONTHLY = 20000   # 한 달 글이 이보다 많으면 통째 받기는 너무 무거움


def _bulk(sub):
    return bool(q("SELECT 1 FROM meta WHERE key=?", (f"bulk:{sub.lower()}",)))


def _sub_volume(sub):
    r = q("SELECT value FROM meta WHERE key=?", (f"vol:{sub.lower()}",))
    if r:
        return int(r[0]["value"])
    ts = call(arctic.monthly_totals, sub, "posts")
    v = max(ts.values()) if ts else 0
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"vol:{sub.lower()}", str(v), time.time()))
    return v


def _scan_terms(sub):
    """이 커뮤니티를 보는 모든 키워드의 글 검색어."""
    out = set()
    for r in q("SELECT keyword_id FROM subreddits WHERE kind='mention' AND lower(name)=lower(?)", (sub,)):
        out.update(reddit_terms(r["keyword_id"]))
    return sorted(out)


def _pat(t):
    t = t.lower()
    if not t.isascii():
        return re.compile(re.escape(t))
    toks = re.findall(r"[a-z0-9]+", t)
    return re.compile(r"(?<![a-z0-9])" + r"[^a-z0-9]*".join(map(re.escape, toks)) + r"(?![a-z0-9])") if toks else None


def make_bulk(sub, kid, prio):
    """검색 대신 통째로 받기로 전환: 남은 글 검색 작업을 지우고 달별 받기 작업으로."""
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"bulk:{sub.lower()}", "1", time.time()))
    x("DELETE FROM jobs WHERE kind='mention' AND lower(sub)=lower(?) AND (term IS NULL OR term NOT LIKE 'c:%') "
      "AND status IN ('queued','hold')", (sub,))
    enqueue_scans(sub, kid, prio)


HEAVY_SUBS = {"skincareaddiction", "watches", "food", "sneakers", "makeupaddiction", "cooking", "japantravel"}   # 한 달 글 4천~1.5만 → 맨 뒤(가벼운 곳부터 채워야 더 많은 키워드가 빨리 참)


def enqueue_scans(sub, kid, prio=3):
    if sub.lower() in HEAVY_SUBS:
        prio = max(prio, 4)
    terms = _scan_terms(sub)
    if not terms:
        return
    ph = ",".join("?" * len(terms))
    have = {}
    cur = all_months()[-1]
    stale = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).isoformat(timespec="seconds")   # 이번 달은 5~6시간마다 다시 셈
    prev = all_months()[-2]
    now_ = dt.datetime.now(dt.timezone.utc)
    settled = now_ >= dt.datetime.fromisoformat(cur + "-01T03:00:00+00:00")   # 달이 바뀌고 3시간 뒤(아카이브가 마지막 글까지 받은 뒤)
    for r in q(f"SELECT term, start, updated_at FROM mention_windows WHERE sub=? AND term IN ({ph}) AND status!='split'", (sub, *terms)):
        if r["start"][:7] == cur and (r["updated_at"] or "") < stale:   # 이번 달은 하루마다 다시 셈(전엔 한 번 받고 멈춤)
            continue
        if r["start"][:7] == prev and settled and (r["updated_at"] or "") < cur + "-01":   # 지난달을 달이 끝나기 전에 센 거면 한 번 더(마지막 몇 시간 글 포함)
            continue
        have.setdefault(r["start"][:7], set()).add(r["term"])
    for m in reversed(all_months()):
        if m < C.MENTION_POST_START:
            break
        if len(have.get(m, ())) < len(terms):
            _add(kid, "scan", -25 if m == cur else -20 if m == prev else prio, sub=sub, month=m)   # 이번 달은 가벼우니 맨 앞(차트 끝이 비지 않게)


def _resume(key, start, sig):
    """이번 달 통째 세기를 이어서(12/22): 지난번에 센 곳(12시간 전까지)은 다시 받지 않고 그 뒤 글만 받음.
    예전엔 몇 시간마다 이번 달 글을 1일부터 전부 다시 받았음. 검색어 목록(sig)이 바뀌었으면 처음부터."""
    r = q("SELECT value FROM meta WHERE key=?", ("ck" + key,))
    c = json.loads(r[0]["value"]) if r else {}
    t0 = int(time.time()) - 12 * 3600
    if c.get("sig") == sig:
        return {"after": c["after"], "skip": c["after"], "ids": [], "cnt": c["cnt"], "n": c["n"], "t0": t0}
    return {"after": start, "skip": 0, "ids": [], "cnt": {}, "n": 0, "t0": t0}


def _mark(p, d):
    """d 를 세기 직전에 부름. 이미 센 글이면 False. 12시간 전을 넘어가는 순간의 값을 '확정'으로 떼어 둠."""
    if d["created_utc"] <= p.get("skip", 0):
        return False
    if p.get("t0") and "base" not in p and d["created_utc"] > p["t0"]:
        p["base"] = {"cnt": dict(p["cnt"]), "n": p["n"]}
    p["n"] += 1
    return True


def _keep(key, p, sig, m):
    """다 셌으면 이어 셀 자리를 저장. 끝난 달은 빠진 글이 없게 처음부터 다시 센 것이므로 지움."""
    x("DELETE FROM meta WHERE key=?", (key,))
    if m == all_months()[-1] and p.get("t0"):
        b = p.get("base") or {"cnt": p["cnt"], "n": p["n"]}
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", ("ck" + key, json.dumps({"after": p["t0"], "sig": sig, **b}), time.time()))
    else:
        x("DELETE FROM meta WHERE key=?", ("ck" + key,))


def do_scan(job):
    import json
    sub, m = job["sub"], job["month"]
    a, b = month_bounds(m)
    key = f"scanp:{sub.lower()}:{m}"
    terms = _scan_terms(sub)
    pats = {t: _pat(t) for t in terms}
    title_only = False   # 통째로 받을 땐 본문도 이미 받으므로 큰 커뮤니티도 제목+본문(제목만이면 실측 2.5배 적게 셈)
    r = q("SELECT value FROM meta WHERE key=?", (key,))
    sig = "|".join(terms)
    p = json.loads(r[0]["value"]) if r else _resume(key, a, sig) if m == all_months()[-1] else {"after": a, "ids": [], "cnt": {}, "n": 0}
    cnt = p["cnt"]
    while True:
        try:
            page = None
            for i in range(6):
                try:
                    page = call(arctic.list_posts, sub, p["after"], b)
                    break
                except arctic.SlowDown:
                    if i == 5:
                        raise
        except arctic.SlowDown as e:   # 받은 데까지 저장, 나머지는 나중에 이어서
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(p), time.time()))
            return _set(job, "queued", f"{e} · {p['n']}개 받음, 이어서", time.time() + 300, job["tries"] + 1)
        except arctic.Outage:
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(p), time.time()))
            raise
        seen = set(p["ids"])
        new = [d for d in page if d["id"] not in seen]
        for d in new:
            if not _mark(p, d):
                continue
            txt = (d.get("title") or "") if title_only else (d.get("title") or "") + "\n" + (d.get("selftext") or "")
            txt = txt.lower()
            for t, pt in pats.items():
                if pt and pt.search(txt):
                    cnt[t] = cnt.get(t, 0) + 1
        if len(page) < 100 or not new:
            break
        last = page[-1]["created_utc"]
        p["ids"] = [d["id"] for d in page if d["created_utc"] == last]
        p["after"] = last
        if p["n"] % 2000 < 100:
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(p), time.time()))
    st = "done" if today() >= dt.date.fromisoformat(b) else "open"
    names = {r["name"] for r in q("SELECT DISTINCT name FROM subreddits WHERE lower(name)=lower(?)", (sub,))} | {sub}   # 키워드마다 대소문자가 다르게 저장된 경우
    for nm in names:
        for t in terms:   # 이 달의 예전 조각 창은 지우고 달 하나로(겹쳐 세지 않게)
            x("DELETE FROM mention_windows WHERE sub=? AND term=? AND substr(start,1,7)=?", (nm, t, m))
            x("INSERT OR REPLACE INTO mention_windows VALUES(?,?,?,?,?,?,?)", (nm, t, a, b, cnt.get(t, 0), st, now_iso()))
    x("DELETE FROM jobs WHERE kind='mention' AND lower(sub)=lower(?) AND month=? AND (term IS NULL OR term NOT LIKE 'c:%') "
      "AND status IN ('queued','hold')", (sub, m))
    _keep(key, p, sig, m)
    _set(job, "done", f"글 {p['n']}개 받아 {len(terms)}개 검색어 셈")


def do_ipscan(job):
    """전용 커뮤니티 한 달 글을 통째로 받아 IP(작품)별로 셈(제목+본문, 한 글에 여러 IP면 각각)."""
    import json
    from . import ipmap
    sub, m = job["sub"], job["month"]
    a, b = month_bounds(m)
    ta = int(dt.datetime.fromisoformat(a).replace(tzinfo=dt.timezone.utc).timestamp())
    tb = int(dt.datetime.fromisoformat(b).replace(tzinfo=dt.timezone.utc).timestamp())
    key = f"ipscan:{sub.lower()}:{m}"
    r = q("SELECT value FROM meta WHERE key=?", (key,))
    sig = hashlib.sha1("|".join(n + rx.pattern for n, rx in ipmap.IPMAP.get(sub.lower(), [])).encode()).hexdigest()[:12]
    p = json.loads(r[0]["value"]) if r else _resume(key, ta, sig) if m == all_months()[-1] else {"after": ta, "ids": [], "cnt": {}, "n": 0}
    cnt = p["cnt"]
    while True:
        try:
            page = None
            for i in range(6):
                try:
                    page = call(arctic.list_posts, sub, p["after"], tb)
                    break
                except arctic.SlowDown:
                    if i == 5:
                        raise
        except arctic.SlowDown as e:
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(p), time.time()))
            return _set(job, "queued", f"{e} · {p['n']}개 받음, 이어서", time.time() + 300, job["tries"] + 1)
        except arctic.Outage:
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(p), time.time()))
            raise
        seen = set(p["ids"])
        new = [d for d in page if d["id"] not in seen]
        for d in new:
            if not _mark(p, d):
                continue
            ips = ipmap.classify(sub, (d.get("title") or "") + "\n" + (d.get("selftext") or ""))
            for ip in ips or ["_none"]:
                cnt[ip] = cnt.get(ip, 0) + 1
        if len(page) < 100 or not new:
            break
        last = page[-1]["created_utc"]
        p["ids"] = [d["id"] for d in page if d["created_utc"] == last]
        p["after"] = last
    _keep(key, p, sig, m)
    cnt["_total"] = p["n"]
    x("DELETE FROM ip_counts WHERE lower(sub)=lower(?) AND month=?", (sub, m))
    for ip, n in cnt.items():
        x("INSERT INTO ip_counts VALUES(?,?,?,?,?)", (sub.lower(), m, ip, n, now_iso()))
    _set(job, "done", f"글 {p['n']}개 IP별로 셈")


def ip_enqueue():
    """IP 사전이 있는 전용 커뮤니티: 안 센 달 + 이번 달. 지난달은 달이 끝난 뒤 한 번만 더."""
    from . import ipmap
    ms = [m for m in all_months() if m >= C.MENTION_POST_START]   # 다른 레딧 차트와 같은 기간(커뮤니티 생기기 전 달은 0개로 끝남)
    for sub in ipmap.IPMAP:
        have = {r["month"]: r["u"] or "" for r in q("SELECT month, MAX(updated_at) u FROM ip_counts WHERE sub=? GROUP BY month", (sub,))}
        kid = (q("SELECT keyword_id FROM subreddits WHERE lower(name)=? LIMIT 1", (sub,)) or [{"keyword_id": 0}])[0]["keyword_id"]
        for m in ms:
            if m not in have or m == ms[-1] or m == ms[-2] and have[m] < ms[-1] + "-01T03":
                _add(kid, "ipscan", 1 if m in ms[-2:] else 4, sub=sub, month=m)


def _real(ts):
    return sum(1 for t in ts if not isinstance(t, float))   # 봇 댓글(float) 제외


def do_mention(job):
    sub = job["sub"]
    if not job["term"].startswith(CPFX) and _bulk(sub):   # 통째로 받기로 바뀐 커뮤니티
        enqueue_scans(sub, job["keyword_id"], job.get("priority") or 3)
        return _set(job, "done", "통째로 받기로 대신")
    a, b = dt.date.fromisoformat(job["start"]), dt.date.fromisoformat(job["end"])
    days = (b - a).days
    was_hold = job["status_before"] == "hold"
    try:
        ts = _search_retry(job, job["start"], job["end"], 3)
        n = _real(ts)
        if days > 40:   # 여러 달짜리 요청: 100건씩 이어 받아 달별로 나눔(달마다 따로 묻는 것보다 요청 수가 훨씬 적음)
            months = [m for m in all_months() if job["start"][:7] <= m and month_bounds(m)[1] <= max(job["end"], month_bounds(job["start"][:7])[1])]
            page = ts
            pages = 1
            broke = False
            while len(page) == 100 and pages < MAX_PAGES:
                try:
                    page = _search_retry(job, page[-1] + 1, job["end"])
                except arctic.SlowDown:   # 중간에 막힘 → 받아 둔 끝난 달은 저장하고 나머지는 다음에(처음부터 다시 받지 않음)
                    broke = True
                    break
                ts = ts + page
                pages += 1
            if len(page) == 100 or broke:  # 다 못 받음 → 받은 것 중 '끝난 달'은 저장하고, 나머지 기간만 다음 작업으로(전엔 전부 버림)
                last_m = dt.datetime.fromtimestamp(ts[-1], dt.timezone.utc).strftime("%Y-%m")
                cnt = {}
                for t in (t for t in ts if not isinstance(t, float)):
                    k = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m")
                    cnt[k] = cnt.get(k, 0) + 1
                for m in [m for m in months if m < last_m]:
                    ma, mb = month_bounds(m)
                    x("INSERT OR REPLACE INTO mention_windows VALUES(?,?,?,?,?,?,?)",
                      (sub, job["term"], ma, mb, cnt.get(m, 0), "done" if today() >= dt.date.fromisoformat(mb) else "open", now_iso()))
                rest = month_bounds(last_m)[0]
                if rest <= job["start"]:   # 한 달 안에서도 다 못 받음 → 그 달은 달 단위 작업(끝까지 이어 받음)으로
                    _add(job["keyword_id"], "mention", 3 if not job["term"].startswith(CPFX) else 5, sub=sub,
                         term=job["term"], month=last_m, start=month_bounds(last_m)[0], end=month_bounds(last_m)[1])
                    rest = month_bounds(last_m)[1]
                if rest < job["end"]:   # 큰 커뮤니티의 남은 기간은 뒤로(작은 곳들을 먼저 끝내 키워드가 빨리 완성되게)
                    _add(job["keyword_id"], "mention", 7 if not job["term"].startswith(CPFX) else 8, sub=sub,
                         term=job["term"], month=job["month"], start=rest, end=job["end"])
                state["sub_streak"][sub] = 0
                return _set(job, "done", f"{len(ts)}건 받음 → ~{last_m} 저장, 나머지는 이어서")
            cnt = {}
            for t in (t for t in ts if not isinstance(t, float)):
                k = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m")
                cnt[k] = cnt.get(k, 0) + 1
            for m in months:
                ma, mb = month_bounds(m)
                x("INSERT OR REPLACE INTO mention_windows VALUES(?,?,?,?,?,?,?)",
                  (sub, job["term"], ma, mb, cnt.get(m, 0),
                   "done" if today() >= dt.date.fromisoformat(mb) else "open", now_iso()))
            state["sub_streak"][sub] = 0
            if job["term"].startswith(CPFX):
                x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"cok:{sub}", "1", time.time()))
            return _set(job, "done", f"{len(ts)}건 · 요청 {pages}번")
        if len(ts) >= 100 and days > 1:   # 한 달 창이 꽉 참 → 반으로 나누지 않고 이어 받기
            page = ts
            while len(page) == 100:
                page = _search_retry(job, page[-1] + 1, job["end"])
                n += _real(page)
            ts = []
        while len(ts) == 100:  # 하루짜리 창인데도 100건: 이어서 받기
            ts = _search(job, ts[-1] + 1, job["end"])
            n += _real(ts)
    except arctic.BadRequest as e:
        return _set(job, "failed", str(e)[:150])
    except arctic.SlowDown as e:
        tries = job["tries"] + 1
        if not job["term"].startswith(CPFX):   # 글 검색이 두 번 막힘 → 감당할 만한 크기면 통째로 받아 직접 셈
            try:
                if _sub_volume(sub) <= SCAN_MAX_MONTHLY:
                    make_bulk(sub, job["keyword_id"], job.get("priority") or 3)
                    return _set(job, "done", f"{e} → 검색 대신 통째로 받기")
            except arctic.SlowDown:
                pass
        st = state["sub_streak"][sub] = state["sub_streak"].get(sub, 0) + 1
        later = time.time() + 6 * 3600
        if was_hold:  # 보류 재시도도 실패 → 이 서브레딧 보류분 전부 뒤로
            x("UPDATE jobs SET next_at=? WHERE sub=? AND kind='mention' AND status IN ('hold','running')", (later, sub))
            return _set(job, "hold", f"{e} (보류 재시도 실패)", later, tries)
        if st >= C.SUB_GIVEUP_STREAK:
            state["sub_streak"][sub] = 0
            x("UPDATE jobs SET status='hold', next_at=?, msg='연속 실패 → 서브레딧 전체 보류(검색 미지원일 수 있음)' "
              "WHERE sub=? AND kind='mention' AND status='queued'", (later, sub))
            return _set(job, "hold", "연속 실패 → 서브레딧 전체 보류(검색 미지원일 수 있음)", later, tries)
        if job["term"].startswith(CPFX):   # 커뮤니티별 댓글 검색 실패 횟수(자동 조절이 봄)
            x("INSERT INTO meta VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1",
              (f"cfail:{sub}", "1", time.time()))
        if days > 400 and tries >= 8:   # 실패는 대부분 아카이브 부하(같은 요청도 됐다 안 됐다) → 쪼개면 요청만 늘어남. 계속 실패할 때만 해 단위로
            _split_years(job)
            return _set(job, "done", f"{e} → 해 단위로 나눔")
        if days > 40 and tries >= 4:   # 긴 창이 네 번 시간 초과 → 달 단위로(2번은 성공률 낮을 때 너무 잘게 쪼개져 오히려 느림)
            for m in reversed([m for m in all_months() if job["start"][:7] <= m < job["end"][:7]] or [job["start"][:7]]):
                _add(job["keyword_id"], "mention", 5 if job["term"].startswith(CPFX) else 3, sub=sub, term=job["term"],
                     month=m, start=month_bounds(m)[0], end=month_bounds(m)[1])
            return _set(job, "done", f"{e} → 달 단위로 나눔")
        if job["term"].startswith(CPFX) and tries >= 1 and days > 1:   # 큰 커뮤니티 댓글은 한 달·한 주도 시간 초과 → 반씩 쪼개 하루 단위까지
            return _split(job, f"{e} → 기간 축소(댓글)")
        if job["term"].startswith(CPFX) and tries >= 6:   # 댓글은 오래 붙잡지 말고 보류 → 다른 달 먼저
            return _set(job, "hold", f"{e} · {tries}회 실패, 나중에 재시도", time.time() + 3600, tries)
        if days <= 40 and days > C.MIN_WINDOW_DAYS and tries >= 6:   # 한 달짜리가 여섯 번 시간 초과 → 반으로(25번 기다리면 반나절 빈칸)
            return _split(job, f"{e} → 기간 축소")
        if tries < C.TRIES_BEFORE_SHRINK:   # 바로 다시 하면 같은 무거운 작업이 줄 맨 앞을 계속 차지 → 실패할수록 조금씩 뒤로
            return _set(job, "queued", f"{e} · 재시도 {tries}회", time.time() + min(1800, 60 * 2 ** tries), tries)
        if days > 300:   # 해 단위가 계속 실패 → 달 단위로
            for m in reversed([m for m in all_months() if m[:4] == job["start"][:4]]):
                _add(job["keyword_id"], "mention", 3, sub=sub, term=job["term"], month=m,
                     start=month_bounds(m)[0], end=month_bounds(m)[1])
            return _set(job, "done", f"{e} → 달 단위로 나눔")
        if days > C.MIN_WINDOW_DAYS:
            return _split(job, f"{e} → 기간 축소")
        return _set(job, "hold", f"{e} · {tries}회 실패", time.time() + 1800, tries)
    state["sub_streak"][sub] = 0
    if job["term"].startswith(CPFX):
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"cok:{sub}", "1", time.time()))
    if was_hold:  # 풀렸으면 같은 서브레딧 보류분도 다시 진행
        x("UPDATE jobs SET status='queued', next_at=0 WHERE sub=? AND kind='mention' AND status='hold'", (sub,))
    _save_window(job, job["start"], job["end"], n, "done" if today() >= b else "open")
    _set(job, "done")


def do_totals(job):
    if q("SELECT 1 FROM meta WHERE key=?", (f"lst:{job['sub'].lower()}",)):   # 월별 통계가 없어 직접 세는 커뮤니티 → 통계 조회 생략
        return _totals_listing(job)
    try:
        posts = call(arctic.monthly_totals, job["sub"], "posts")
        comments = call(arctic.monthly_totals, job["sub"], "comments")
    except arctic.BadRequest as e:
        return _set(job, "failed", str(e)[:150])
    except arctic.SlowDown as e:
        t = job["tries"] + 1
        return _set(job, "hold" if t >= 6 else "queued", f"{e} · 재시도 {t}회",
                    time.time() + 3600 if t >= 6 else 0, t)
    if not posts and not comments:   # 작은 커뮤니티는 아카이브에 월별 통계가 없음 → 글·댓글 목록을 넘기며 직접 셈
        return _totals_listing(job)
    for m in sorted(set(posts) | set(comments)):
        x("INSERT OR REPLACE INTO sub_monthly VALUES(?,?,?,?,?)",
          (job["sub"], m, posts.get(m, 0), comments.get(m, 0), now_iso()))
    _set(job, "done", "")


def _ts(m):
    return dt.datetime.strptime(m + "-01", "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()


def _totals_listing(job, budget=240):
    """월별 통계가 없는 전용 커뮤니티: 글·댓글을 100개씩 넘기며 달별로 셈. 한 번에 4분만 하고 진행 상황을 저장해 이어 함.
    다 세면 다음부터는 지난달부터만 다시 셈."""
    sub = job["sub"]
    key = f"lst:{sub.lower()}"
    r = q("SELECT value FROM meta WHERE key=?", (key,))
    st = json.loads(r[0]["value"]) if r else {}
    if "what" not in st:   # 새 회차 시작
        st = {"from": st.get("from", C.START_DATE[:7]), "what": "posts", "after": None, "acc": {"posts": {}, "comments": {}}}
    end = time.time()
    t0 = time.time()
    while st["what"]:
        after = st["after"] or _ts(st["from"])
        before = min(end, after + 31 * 86400)   # 한 번에 한 달 범위만(넓게 물으면 아카이브가 시간 초과 422)
        try:
            ts = call(arctic.list_times, sub, st["what"], after, before)
        except arctic.BadRequest as e:
            return _set(job, "failed", str(e)[:150])
        except arctic.Outage:
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(st), time.time()))
            raise
        except arctic.SlowDown as e:   # 아카이브가 가끔 시간 초과(422) → 잠깐 쉬고 그 자리에서 다시(진행은 유지)
            st["fails"] = st.get("fails", 0) + 1
            if st["fails"] % 5 and time.time() - t0 < budget:
                time.sleep(10)
                continue
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(st), time.time()))
            return _set(job, "queued", f"{e} · 직접 세는 중", time.time() + 120, 0)
        acc = st["acc"][st["what"]]
        for t_ in ts:
            m = dt.datetime.fromtimestamp(t_, dt.timezone.utc).strftime("%Y-%m")
            acc[m] = acc.get(m, 0) + 1
        if len(ts) < 100 and before < end:
            st["after"] = int(before)   # 이 달 범위는 끝 → 다음 범위로
        elif len(ts) < 100:
            st["what"], st["after"] = ("comments" if st["what"] == "posts" else None), None
        else:
            st["after"] = int(ts[-1])   # 같은 초에 여러 개면 경계에서 겹칠 수 있어 아래에서 다음 초부터
            st["after"] += 1
        if time.time() - t0 > budget and st["what"]:
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(st), time.time()))
            m = dt.datetime.fromtimestamp(st["after"] or _ts(st["from"]), dt.timezone.utc).strftime("%Y-%m")
            return _set(job, "queued", f"직접 세는 중({st['what']} {m}까지)", 0, 0)
    # 다 셈 → 시작 달부터 이번 달까지 모두 저장(없는 달은 0)
    cur = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
    y, mo = map(int, st["from"].split("-"))
    x("BEGIN")
    while f"{y}-{mo:02d}" <= cur:
        m = f"{y}-{mo:02d}"
        x("INSERT OR REPLACE INTO sub_monthly VALUES(?,?,?,?,?)",
          (sub, m, st["acc"]["posts"].get(m, 0), st["acc"]["comments"].get(m, 0), now_iso()))
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    x("COMMIT")
    y, mo = map(int, cur.split("-"))
    prev = f"{y - 1}-12" if mo == 1 else f"{y}-{mo - 1:02d}"
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps({"from": prev}), time.time()))
    n = sum(st["acc"]["posts"].values())
    _set(job, "done", "" if n else "글 없음(직접 셈)")


def _trends_none(kid, g, r, m):
    """검색량이 없어 구글이 빈 값을 준 조합: 7일 동안은 다시 안 물음(예전엔 매일 같은 빈 요청을 보냈음)."""
    return bool(q("SELECT 1 FROM meta WHERE key=? AND updated_at>?", (f"tr_none:{kid}:{g}:{r}:{m}", time.time() - 7 * 86400)))


def _trends_gap():
    """구글에 한 번 물은 뒤엔(결과가 어떻든) 다음 트렌드 요청을 간격만큼 뒤로."""
    x("UPDATE jobs SET next_at=? WHERE kind='trends' AND status='queued' AND next_at<?", (time.time() + autotune.gap("trends"),) * 2)


def _trends_pause(job, why):
    """구글이 막았을 때(429·엉터리 표본): 트렌드 작업 전체를 쉬게 함. 연달아 막히면 40분→80분→160분→…최대 6시간.
    쉬는 동안엔 요청을 하나도 안 보냄(다시 열릴 때 한 건만 보내 보고, 되면 그때부터 간격 지키며 이어 감)."""
    autotune.record("trends", False)
    r = q("SELECT value FROM meta WHERE key='trends_blocks'")
    n = int(r[0]["value"]) + 1 if r else 1
    x("INSERT OR REPLACE INTO meta VALUES('trends_blocks',?,?)", (str(n), time.time()))
    wait = min(2400 * 2 ** (n - 1), 6 * 3600)
    x("UPDATE jobs SET next_at=? WHERE kind='trends' AND status IN ('queued','hold')", (time.time() + wait,))
    autotune.note(f"구글 트렌드 {why} · 트렌드 전체 {int(wait / 60)}분 쉬기 ({n}번 연속)")
    return _set(job, "queued", f"구글이 {why} · {int(wait / 60)}분 뒤 재시도", time.time() + wait, job["tries"] + 1)


def _trends_ok():
    autotune.record("trends", True)
    r = q("SELECT value FROM meta WHERE key='trends_blocks'")
    if r and r[0]["value"] != "0":
        x("INSERT OR REPLACE INTO meta VALUES('trends_blocks','0',?)", (time.time(),))
        autotune.note("구글 트렌드 다시 받아짐")


def _trend_terms(kid, gprop, geo, kind):
    """구글에 물을 말: 맞는 주제가 있으면 그 주제 하나, 아니면 검색어 표기들(일본은 일본어 검색어)."""
    m = topics.use(kid, gprop, geo, kind)
    if m:
        return [m]
    if geo == "JP":
        ja = q("SELECT value FROM meta WHERE key=?", (f"ja:{kid}",))
        return [json.loads(ja[0]["value"])["term"]] if ja else []
    g = topics.gterms(topics.name(kid))
    if g:
        return g[:5]
    return [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))][:5]


def _trends_batch(job, qy):
    """하나로 묻는 키워드(주제이거나 표기가 하나)는 크기가 비슷한 것끼리 다섯 개까지 한 요청에(12/22).
    묶으면 최고가 100이 아닐 수 있어 자기 최고를 100으로 다시 맞춤. 너무 눌린 것(최고 45 미만)은 쓰지 않고 다시 받음."""
    gp, geo, mo = job["gprop"], job["geo"], job.get("month") or ""
    kind = "W" if mo == "W" else "M"
    gkey = geo if gp == "web" else f"{gp}:{geo}"
    names = {r["id"]: r["name"] for r in q("SELECT id, name FROM keywords")}

    def node(kid, t):
        return names[kid] + (joint.T if t.startswith("/") else "")
    if job["keyword_id"] not in names:
        return _set(job, "done", "키워드 없음")
    if qy.startswith("/") and kind == "W" and topics.live(job["keyword_id"], gp, geo, kind) != qy:   # 묶음에서 이미 너무 좁다고 나온 주제는 다시 묻지 않음
        z = joint.ratio(gkey, names[job["keyword_id"]])
        why = topics.narrow(names[job["keyword_id"]], z)
        if why:
            topics.set_bad(job["keyword_id"], gp, geo, kind, qy, why)
            qy = (_trend_terms(job["keyword_id"], gp, geo, kind) + [""])[0]
            if not qy.startswith("/"):
                return _set(job, "done", "주제가 너무 좁아 검색어를 씀")
    me, pool = node(job["keyword_id"], qy), {}
    for r in q("SELECT j.* FROM jobs j LEFT JOIN krank k ON k.keyword_id=j.keyword_id WHERE j.kind='trends' AND j.status='queued' AND j.gprop=? AND j.geo=? "
               "AND IFNULL(j.month,'')=? AND j.id!=? ORDER BY j.priority, IFNULL(k.rank,9999), j.id", (gp, geo, mo, job["id"])):
        if r["keyword_id"] in names and r["keyword_id"] != job["keyword_id"]:
            t = _trend_terms(r["keyword_id"], gp, geo, kind)
            if len(t) == 1 and t[0] != qy and t[0] not in [v[1] for v in pool.values()]:
                pool[node(r["keyword_id"], t[0])] = (dict(r), t[0])
    mates, br = joint.companions(gkey, me, list(pool), job["tries"])
    if br and (br[1] == qy or br[1] in [pool[n][1] for n in mates]):
        br = None
    if kind == "M":
        br = None   # 월별은 크기를 이미 아는 것끼리만 묶음
        if me not in joint.graph(gkey)["scale"]:
            mates = []
    items = [(me, job, qy)]
    for n in mates:
        j, t = pool[n]
        if x("UPDATE jobs SET status='running' WHERE id=? AND status='queued'", (j["id"],)).rowcount:
            items.append((n, j, t))

    def back():
        for _, j, _t in items[1:]:
            x("UPDATE jobs SET status='queued' WHERE id=? AND status='running'", (j["id"],))
    try:
        ask = [t for _, _, t in items] + ([br[1]] if br else [])
        own = {}   # 자리가 남으면 그 키워드의 검색어도 같이 물어 주제가 너무 좁지 않은지 견줌(요청 수는 그대로)
        for n, j, t in items if kind == "W" and gp == "web" else []:
            v = [{"term": g_} for g_ in topics.gterms(names[j["keyword_id"]])] or q("SELECT term FROM variants WHERE keyword_id=?", (j["keyword_id"],))
            if len(ask) < 5 and t.startswith("/") and len(v) == 1 and v[0]["term"] not in ask and joint.ratio(gkey, names[j["keyword_id"]]) is None:
                own[names[j["keyword_id"]]] = v[0]["term"]
                ask.append(v[0]["term"])
        g, r_ = "" if gp == "web" else gp, "" if geo == "WW" else geo
        data = trends.fetch_weekly(ask, g, r_) if kind == "W" else trends.fetch(ask, g, r_, C.START_DATE, today().isoformat())
    except trends.TrendsBlocked:
        back()
        return _trends_pause(job, "요청 과다(429)로 잠시 막음")
    except Exception:
        back()
        raise

    def zf(vals):
        vals = vals[-104:] if kind == "W" else vals[-24:]
        return sum(1 for v in vals if not v) / len(vals) if vals else 1.0
    seen = {t: [v for _, v, _ in data.get(t, [])] for t in ask}
    fine = [t for t in ask if max(seen[t], default=0) >= 3 and zf(seen[t]) < 0.3]
    if kind == "W" and len(ask) > 1 and fine:
        ser = {n: {w: v for w, v, p in data.get(t, []) if not p} for n, _, t in items}
        tm = {n: [t] for n, _, t in items}
        if br:
            ser[br[0]], tm[br[0]] = {w: v for w, v, p in data.get(br[1], []) if not p}, [br[1]]
        for n, t in own.items():
            ser[n], tm[n] = {w: v for w, v, p in data.get(t, []) if not p}, [t]
        try:
            joint.save_batch(gkey, ser, tm)
        except Exception as e:
            print("joint batch:", type(e).__name__, e, flush=True)
    garbage = False
    for i, (n, j, t) in enumerate(items):
        try:
            garbage |= _trends_store(j, kind, t, data.get(t, []), len(ask), bool([f for f in fine if f != t]), zf) == "garbage"
        except Exception as e:
            try:
                x("ROLLBACK")
            except Exception:
                pass
            _again(j, e)
            print("trends store:", n, type(e).__name__, e, flush=True)
    if garbage:   # 구글이 막기 직전에 주는 엉터리 표본 → 트렌드 전체 쉼
        return _trends_pause(job, "엉터리 표본(대부분 0)을 줌 · 예전 값 유지")
    _trends_gap()
    _trends_ok()


def _trends_store(job, kind, t, pts, n, others, zf):
    """묶음 속 키워드 하나의 값을 저장. others: 같은 요청의 다른 값은 멀쩡했나."""
    kid, gp, geo = job["keyword_id"], job["gprop"], job["geo"]
    topic, batch = t.startswith("/"), f"{kid}:{gp}:{geo}"
    mx = max((v for _, v, _ in pts), default=0)
    again = lambda why: _set(job, "queued", why, time.time() + autotune.gap("trends"), job["tries"] + 1)
    if topic and kind == "W" and topics.live(kid, gp, geo, kind) != t:   # 같은 요청들로 잰 크기: 주제가 검색어 하나보다 훨씬 작으면 엉뚱하거나 좁은 주제
        why = topics.narrow(topics.name(kid), joint.ratio(geo if gp == "web" else f"{gp}:{geo}", topics.name(kid)))
        if why:
            topics.set_bad(kid, gp, geo, kind, t, why)
            return _set(job, "done", f"주제 값이 이상해({why}) 다른 주제나 검색어를 씀")
    if mx < 45 and n > 1 and job["tries"] < 4:
        return again("크기 차이가 커서 다시 받음")
    if mx <= 0:
        if topic:
            topics.set_bad(kid, gp, geo, kind, t, "주제 검색량이 없음")
            return _set(job, "done", "주제 검색량이 없어 검색어를 씀")
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"tr_none:{kid}:{gp}:{geo}:{kind}", "1", time.time()))
        return _set(job, "done", "데이터 없음(검색량 부족)")
    new = [(w, round(v * 100 / mx, 1), p) for w, v, p in pts]
    if topic:   # 구글이 늦게 만든 주제: 생기기 전 구간을 검색어 값으로 이어 줌
        full = topics.join({w: v for w, v, p in new if not p}, topics.ref(kid, gp, geo, kind))
        top = max(max(full.values(), default=0), 100) / 100
        new = [(w, round(full.get(w, v) / top, 1), p) for w, v, p in new]
    if kind == "W":
        old = {r["week"]: r["value"] for r in q("SELECT week, value FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=? ORDER BY week", (kid, gp, geo))}
    else:
        old = {}
        for r in q("SELECT month, value FROM trends WHERE batch=? ORDER BY month", (batch,)):
            old[r["month"]] = old.get(r["month"], 0) + r["value"]
    nz, oz = zf([v for _, v, _ in new]), zf(list(old.values())) if len(old) > (100 if kind == "W" else 24) else 1.0
    if nz >= 0.5 and oz < 0.2:
        if not others and job["tries"] < 3:
            x("UPDATE jobs SET tries=tries+1, status='queued' WHERE id=?", (job["id"],))
            job["tries"] += 1
            return "garbage"
        if topic:
            topics.set_bad(kid, gp, geo, kind, t, "값이 거의 0")
        return _set(job, "done", f"0이 {nz:.0%} · 예전 값 유지")
    was = topics.live(kid, gp, geo, kind)
    if topic:   # 매주 다시 받을 때도 봄(구글이 주제 범위를 바꾸면 갑자기 뜀)
        why = topics.check({w: v for w, v, p in new if not p}, topics.ref(kid, gp, geo, kind))
        if why:
            topics.set_bad(kid, gp, geo, kind, t, why)
            if was:
                topics.revert(kid, gp, geo, kind)
            return _set(job, "done", f"주제 값이 이상해({why}) 검색어를 씀")
    x("BEGIN")
    if topic and was != t:
        topics.switch(kid, gp, geo, kind, t, max((w for w, _, p in new if not p), default=None))
    elif not topic and was:
        x("DELETE FROM gbasis WHERE keyword_id=? AND gprop=? AND geo=? AND kind=?", (kid, gp, geo, kind))
    if kind == "W":
        x("DELETE FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=?", (kid, gp, geo))
        for w, v, p in new:
            x("INSERT INTO trends_w VALUES(?,?,?,?,?,?,?)", (kid, gp, geo, w, v, int(p), now_iso()))
    else:
        x("DELETE FROM trends WHERE batch=?", (batch,))
        for m, v, p in new:
            x("INSERT OR REPLACE INTO trends VALUES(?,?,?,?,?,?,?,0,?)", (batch, t, gp, geo, m, v, int(p), now_iso()))
    x("COMMIT")
    return _set(job, "done")


def do_trends(job):
    kid = job["keyword_id"]
    terms = _trend_terms(kid, job["gprop"], job["geo"], "W" if job.get("month") == "W" else "M")
    if not terms:
        return _set(job, "done", "검색어 없음")
    if len(terms) == 1:
        return _trends_batch(job, terms[0])
    gprop = "" if job["gprop"] == "web" else job["gprop"]
    geo = "" if job["geo"] == "WW" else job["geo"]
    weekly = job.get("month") == "W"
    # 크기 비교: 아직 기준이 안 맞춰진 키워드면 작은 '다리' 검색어 하나를 같은 요청에 얹음(요청 수는 그대로)
    br = joint.bridge_for(kid, job["geo"], terms) if weekly and job["gprop"] == "web" else None
    try:
        data = trends.fetch_weekly(terms + [br[1]] if br else terms, gprop, geo) if weekly else trends.fetch(terms, gprop, geo, C.START_DATE, today().isoformat())
    except trends.TrendsBlocked:
        # 구글이 429로 막으면 계속 두드릴수록 오래 막힘 → 트렌드 작업 전체를 40분, 80분, 160분… 최대 6시간 뒤로 미룸
        return _trends_pause(job, "요청 과다(429)로 잠시 막음")
    if br:
        keep = joint.save_weekly(kid, job["geo"], terms, data, br)
        data.pop(br[1], None)
        if not keep:   # 다리가 더 커서 이 키워드 값이 눌림 → 크기만 쓰고, 흐름 값은 다음 차례에 혼자 다시(키워드당 한 번뿐)
            _set(job, "queued", "크기 기준 받음 · 흐름 값은 다음 차례에", time.time() + autotune.gap("trends"))
            _trends_gap()
            return _trends_ok()
    if weekly:   # 주간: 표기별 값을 합쳐 키워드 하나의 주간 선으로 저장
        tot = {}
        for term, pts in data.items():
            for w, v, partial in pts:
                a = tot.setdefault(w, [0.0, 0])
                a[0] += v
                a[1] = max(a[1], int(partial))
        # 구글이 막기 직전엔 '대부분 0 + 가끔 튀는 값' 같은 엉터리 표본을 줌(샤크닌자 유튜브 94%가 0) → 저장 안 하고 나중에 다시
        def zf(vals):
            vals = vals[-104:]
            return sum(1 for v in vals if v == 0) / len(vals) if vals else 0
        new_z = zf([tot[w][0] for w in sorted(tot)])
        old_v = [r["value"] for r in q("SELECT value FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=? ORDER BY week", (kid, job["gprop"], job["geo"]))]
        if tot and new_z >= 0.5 and len(old_v) > 100 and zf(old_v) < 0.2:
            # 이것도 '막힘'이다. 예전엔 이 작업만 6시간 미루고 다음 트렌드 작업을 쉬지 않고 바로 보냈음
            # → 6시간마다 140건을 몰아 보내 구글이 계속 막아 둠(12/11부터 사흘 넘게 멈춤). 이제 트렌드 작업 전체를 쉬게 함.
            if job["tries"] + 1 < 4:
                return _trends_pause(job, f"엉터리 표본(0이 {new_z:.0%})을 줌 · 예전 값 유지")
            autotune.record("trends", False)
            _set(job, "done", f"구글이 계속 엉터리 표본(0이 {new_z:.0%}) · 예전 값 유지")
            return _trends_gap()   # 예전엔 여기서 간격 없이 다음 요청을 바로 보내 또 막혔음
        x("BEGIN")
        x("DELETE FROM gbasis WHERE keyword_id=? AND gprop=? AND geo=? AND kind='W'", (kid, job["gprop"], job["geo"]))
        x("DELETE FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=?", (kid, job["gprop"], job["geo"]))
        for w, (v, p_) in tot.items():
            x("INSERT INTO trends_w VALUES(?,?,?,?,?,?,?)", (kid, job["gprop"], job["geo"], w, v, p_, now_iso()))
        x("COMMIT")
        _set(job, "done", "" if tot else "데이터 없음(검색량 부족)")
        if not tot:
            x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"tr_none:{kid}:{job['gprop']}:{job['geo']}:W", "1", time.time()))
        _trends_gap()
        _trends_ok()
        return
    batch = f"{kid}:{job['gprop']}:{job['geo']}"
    x("BEGIN")
    x("DELETE FROM gbasis WHERE keyword_id=? AND gprop=? AND geo=? AND kind='M'", (kid, job["gprop"], job["geo"]))
    x("DELETE FROM trends WHERE batch=?", (batch,))
    for term, pts in data.items():
        for m, v, partial in pts:
            x("INSERT OR REPLACE INTO trends VALUES(?,?,?,?,?,?,?,0,?)",
              (batch, term, job["gprop"], job["geo"], m, v, int(partial), now_iso()))
    x("COMMIT")
    _set(job, "done", "" if any(data.values()) else "데이터 없음(검색량 부족)")
    if not any(data.values()):
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"tr_none:{kid}:{job['gprop']}:{job['geo']}:M", "1", time.time()))
    _trends_gap()   # 구글 트렌드는 연달아 부르면 막힘 → 다음 요청은 간격(5분~) 뒤에
    _trends_ok()


def do_discover(job):
    kid = job["keyword_id"]
    mine = {r["name"].lower() for r in q("SELECT name FROM subreddits WHERE keyword_id=?", (kid,))}
    score = {}

    def retry(fn, *a):   # 422가 흔해서 몇 번 다시 시도
        for i in range(8):
            try:
                return call(fn, *a)
            except arctic.SlowDown:
                if i == 7:
                    raise

    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
    since = (today() - dt.timedelta(days=180)).isoformat()   # 6개월만 봄(1년은 아카이브가 자주 시간 초과)
    until = (today() + dt.timedelta(days=1)).isoformat()
    # 직접 넣어 준 후보(아직 언급 수를 안 센 것)는 먼저 확인
    seeded = [r["name"] for r in q("SELECT name FROM candidates WHERE keyword_id=? AND hits IS NULL", (kid,))
              if r["name"].lower() not in mine]
    authors = []
    try:
        # 출발점 1: 전용 서브레딧에서 글을 많이 쓴 사람
        for own in q("SELECT name FROM subreddits WHERE keyword_id=? AND kind='own'", (kid,)):
            authors += retry(arctic.top_authors, own["name"])
        # 출발점 2: 이미 추적 중인 서브레딧에서 키워드를 제목에 쓴 사람 (전용 서브레딧이 없어도 넓혀 감)
        for men in q("SELECT name FROM subreddits WHERE keyword_id=? AND kind='mention' LIMIT 4", (kid,)):
            for t in terms[:2]:
                try:
                    authors += retry(arctic.keyword_authors, men["name"], t, since)
                except arctic.SlowDown:
                    continue
        for author in list(dict.fromkeys(authors))[:14]:
            try:
                for sub, _ in retry(arctic.author_subreddits, author):
                    if sub.lower() not in mine and not sub.startswith("u_"):
                        score[sub] = score.get(sub, 0) + 1
            except arctic.SlowDown:
                continue
    except (arctic.SlowDown, arctic.BadRequest) as e:
        if not score and not seeded:   # 나중에 다시
            t = job["tries"] + 1
            return _set(job, "failed" if t >= 5 else "queued", f"{e} · 재시도 {t}회"[:150], time.time() + 900, t)
    order = seeded + [s_ for s_, _ in sorted(score.items(), key=lambda kv: -kv[1]) if s_ not in seeded][:12]
    # 후보마다 최근 1년간 제목에 키워드가 몇 번 나왔는지 센 뒤, 많은 순으로 자동 추적
    results = []
    for sub in order:
        hits = None
        try:
            hits = 0
            for t in terms:
                for _ in range(5):
                    try:
                        hits += len(call(arctic.search_posts, sub, t, since, until))
                        break
                    except arctic.SlowDown:
                        continue
        except arctic.BadRequest:
            hits = None
        results.append((sub, score.get(sub, 0), hits))
        x("INSERT OR REPLACE INTO candidates(keyword_id,name,score,hits) VALUES(?,?,?,?)",
          (kid, sub, score.get(sub, 0), -1 if hits is None else hits))   # 진행 상황이 보이게 바로 기록
    # 이번에 센 것만 지우고 다시 씀(작업 도중 새로 들어온 미확인 후보는 남겨 둠)
    x("DELETE FROM candidates WHERE keyword_id=? AND hits IS NOT NULL", (kid,))
    added = q("SELECT COUNT(*) n FROM subreddits WHERE keyword_id=? AND kind='mention'", (kid,))[0]["n"]
    for sub, sc, hits in sorted(results, key=lambda r: -(r[2] or 0)):
        if hits is not None and hits >= C.AUTO_ADD_MIN_HITS and added < C.AUTO_ADD_MAX:
            x("INSERT OR IGNORE INTO subreddits VALUES(?,?,'mention')", (kid, sub))
            added += 1
        else:
            x("INSERT OR REPLACE INTO candidates(keyword_id,name,score,hits) VALUES(?,?,?,?)",
              (kid, sub, sc, -1 if hits is None else hits))
    left = q("SELECT 1 FROM candidates WHERE keyword_id=? AND hits IS NULL LIMIT 1", (kid,))
    if not left:
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"disc_{kid}", "1", time.time()))
    _set(job, "done")
    if left:   # 도중에 들어온 후보가 있으면 바로 한 번 더
        _add(kid, "discover", 1)
    enqueue_keyword(kid)


# ── 틱톡 ──────────────────────────────────────────────
def do_tiktok(job):
    kid = job["keyword_id"]
    tags = list(dict.fromkeys(filter(None, (tiktok.tag_for(r["term"]) for r in q(
        "SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))))))
    try:
        stats = tiktok.hashtag_stats(tags)
        autotune.record("tiktok", True)
    except tiktok.TikTokError as e:
        autotune.record("tiktok", False)
        t = job["tries"] + 1
        wait = 1800 * t if t < 4 else 20 * 3600
        return _set(job, "hold" if t >= 4 else "queued", f"{e} · 재시도 {t}회"[:150], time.time() + wait, t)
    for tag, st in stats.items():
        if st:
            x("INSERT OR REPLACE INTO tt_snapshots VALUES(?,?,?,?,?)", (kid, tag, today().isoformat(), st["videos"], st["views"]))
    _set(job, "done", "" if any(stats.values()) else "해시태그 없음")


# ── 유튜브 ──────────────────────────────────────────────
def yt_key():
    if C.YT_API_KEY:
        return C.YT_API_KEY
    r = q("SELECT value FROM meta WHERE key='yt_key'")
    return r[0]["value"] if r else ""


def _yt_fail(job, e):
    if isinstance(e, youtube.QuotaExceeded):   # 한도는 태평양 시간 자정에 초기화 → 그때까지 유튜브 작업만 미룸
        pt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=8)
        reset = (pt.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1, minutes=10)
                 + dt.timedelta(hours=8)).timestamp()
        x("UPDATE jobs SET next_at=?, msg='유튜브 하루 한도 소진 → 내일 이어서' "
          "WHERE kind IN ('yt','ytstats','ytc') AND status IN ('queued','running')", (reset,))
        return _set(job, "queued", "유튜브 하루 한도 소진 → 내일 이어서", reset)
    if isinstance(e, youtube.KeyInvalid):
        x("UPDATE jobs SET status='hold', next_at=?, msg=? WHERE kind IN ('yt','ytstats') AND status='queued'",
          (time.time() + 86400, f"API 키 문제: {e}"[:150]))
        return _set(job, "hold", f"API 키 문제: {e}"[:150], time.time() + 86400)
    t = job["tries"] + 1
    wait = 6 * 3600 if t >= 5 else 60 * 2 ** t
    x("UPDATE jobs SET next_at=? WHERE kind IN ('yt','ytc') AND status='queued' AND keyword_id=?",
      (time.time() + min(wait, 1800), job["keyword_id"]))
    return _set(job, "hold" if t >= 5 else "queued", f"{e} · 재시도 {t}회"[:150], time.time() + wait, t)


def _yt_store(kid, key, ids, terms):
    """통계를 받아 저장. 제목·설명·태그에 키워드가 실제로 든 영상만 남김."""
    kept = 0
    for i in range(0, len(ids), 50):
        for v in youtube.videos(key, ids[i:i + 50]):
            if not yt_hit(v["text"], terms):
                continue
            kept += 1
            x("INSERT OR REPLACE INTO yt_videos VALUES(?,?,?,?,?,?,?,?,?,?)",
              (kid, v["id"], v["published"], v["title"], v["channel"], v["views"], v["likes"], v["comments"],
               now_iso(), now_iso()))
    return kept


def _nz(t):
    """점·따옴표·하이픈 등을 띄어쓰기로: 'Dr. Althea'·'Dr.Althea' = 'dr althea', "D'Alba" = 'd alba'."""
    return " ".join(re.sub(r"[^0-9a-z가-힣ぁ-ヿ一-鿿]+", " ", (t or "").lower()).split())


def yt_hit(text, terms):
    """영상 글(제목·설명·채널)에 표기가 들었나. 원래대로 + 문장부호를 띄어쓰기로 바꿔서 + 띄어쓰기 없이."""
    tn = _nz(text)
    tc = tn.replace(" ", "")
    return any(k in text or k.replace(" ", "") in text or _nz(k) in tn or _nz(k).replace(" ", "") in tc for k in terms)


def _ytw(fn, *a):
    wait = max(state.get("ytw_next", 0), autotune.PAUSE.get("youtube", 0)) - time.time()
    if wait > 0:
        time.sleep(wait)
    try:
        r = fn(*a)
        autotune.record("youtube", True)
        state["yt_streak"], state["yt_pauses"] = 0, 0
        return r
    except Exception as e:
        autotune.record("youtube", False)
        errs = state.setdefault("yt_errs", {})
        k = str(e)[:60]
        errs[k] = errs.get(k, 0) + 1
        # 연달아 막히면(403) 계속 두드리지 말고 쉼: 1시간 → 2 → 4 → 최대 6시간. 쉬는 동안엔 공식 API 키가 있으면 그걸로
        state["yt_streak"] = state.get("yt_streak", 0) + 1
        if state["yt_streak"] >= 8:
            n = state.get("yt_pauses", 0)
            autotune.PAUSE["youtube"] = time.time() + min(6, 2 ** n) * 3600
            autotune.note(f"유튜브가 계속 막음(403) → {min(6, 2 ** n)}시간 쉬고 다시 시도")
            state["yt_pauses"], state["yt_streak"] = n + 1, 0
        raise
    finally:
        state["ytw_next"] = time.time() + C.YT_WEB_GAP


def _yt_sample_days(a0, b):
    """표본으로 셀 날: 3·11·19·27일(요일이 하루씩 밀려 4개 요일이 섞임). 이번 달이면 지난 날만."""
    t = today()
    days = [a0 + dt.timedelta(d) for d in (2, 10, 18, 26) if a0 + dt.timedelta(d) < min(b, t)]
    if not days:   # 월초: 지난 날 전부
        days = [a0 + dt.timedelta(d) for d in range((min(b, t) - a0).days)]
    return days


YT_DAY_AGE = 2   # 이틀 전 하루치를 셈(어제 것은 유튜브에 덜 올라와 있음). 늘 같은 나이에 세야 달마다 비교됨


def do_ytday(job):
    """그 날짜 하루만 검색해 결과가 끝날 때까지 다 받아 셈. 하루는 유튜브 검색 한도(수백 개)에 거의 안 걸리고,
    늘 이틀 지난 시점에 세므로 '오래된 영상을 숨기는' 문제도 없음 → 날마다 쌓으면 정확한 월별·주별 업로드 수."""
    kid, day = job["keyword_id"], job["start"]
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
    if not terms:
        return _set(job, "done", "표기 없음")
    d0 = dt.date.fromisoformat(day)
    d1 = (d0 + dt.timedelta(1)).isoformat()
    groups = [terms[0]] if len(terms) == 1 else [terms] if len(terms) <= 4 else [terms[i:i + 4] for i in range(0, min(len(terms), 16), 4)]
    found, pages_all = {}, 0
    try:
        for t in groups:
            token, pages, dry = None, 0, 0
            while True:
                for i in range(4):
                    try:
                        vids, token = _ytw(youtube_web.search_page, t, day, d1, token)
                        break
                    except youtube.YTError:
                        if i == 3:
                            raise
                        time.sleep((5, 20, 60)[i])
                pages += 1
                hit = 0
                for v in vids:
                    if yt_hit(v["text"], terms):
                        hit += v["id"] not in found
                        found[v["id"]] = v
                dry = dry + 1 if hit == 0 else 0
                if not token or not vids or dry >= 2 or pages >= 40:
                    break
            pages_all += pages
    except youtube.YTError as e:
        return _yt_fail(job, e)
    age = (today() - d0).days
    x("INSERT OR REPLACE INTO yt_daily VALUES(?,?,?,?,?,?)", (kid, day, len(found), pages_all, age, now_iso()))
    for v in found.values():   # 조회수 상위 영상 목록용으로 영상도 저장(게시일은 그 날짜)
        x("INSERT INTO yt_videos(keyword_id,video_id,published,title,channel,views,likes,comments,updated_at) "
          "VALUES(?,?,?,?,?,?,0,0,?) ON CONFLICT(keyword_id,video_id) DO UPDATE SET "
          "views=excluded.views, title=excluded.title, channel=excluded.channel, updated_at=excluded.updated_at",
          (kid, v["id"], day, v["title"], v["channel"], v["views"], now_iso()))
    _set(job, "done", f"{day} 영상 {len(found)}개 ({pages_all}페이지)")


def ytday_enqueue(backfill=0):
    """키워드마다 이틀 전 하루치(맨 앞). backfill>0이면 그 전 날들 중 안 센 날도(뒤로)."""
    t = today()
    target = t - dt.timedelta(YT_DAY_AGE)
    for k in q("SELECT id FROM keywords"):
        have = {r["day"] for r in q("SELECT day FROM yt_daily WHERE keyword_id=? AND day>=?", (k["id"], (target - dt.timedelta(backfill)).isoformat()))}
        for i in range(0, backfill + 1):
            d = (target - dt.timedelta(i)).isoformat()
            if d not in have:
                _add(k["id"], "ytday", 1 if i == 0 else 6, start=d, month=d[:7])


def yt_equalize(kid, priority=3):
    """유튜브는 한 번 검색에 수백 개까지만 줌 → 큰 키워드는 한 달 숫자가 실제보다 훨씬 적고 들쭉날쭉(카시오: 실제 하루 ~150개인데 한 달 300).
    큰 키워드는 모든 달을 하루 단위 표본(4일)으로 추정. 작은 키워드는 3페이지 한도 달만 8페이지로."""
    return 0   # 더는 안 씀: 업로드 수는 하루 단위(ytday)로 셈. 달 단위 검색은 조회수 상위 영상 목록용으로 얕게만


def do_yt_web(job):
    """키 없는 방식: 한 달 기간으로 검색해 영상 목록·조회수를 받음."""
    kid = job["keyword_id"]
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
    b = dt.date.fromisoformat(job["end"])
    found, capped = {}, 0
    t0 = now_iso()   # 받기 시작한 시각: 이번에 본 영상만 세려고(예전에 본 영상까지 합치면 자주 다시 받은 달만 부풀었음)
    try:
        groups = [terms[0]] if len(terms) == 1 else [terms] if len(terms) <= 4 else [terms[i:i + 4] for i in range(0, min(len(terms), 16), 4)]
        a0 = dt.date.fromisoformat(job["start"])
        mid = (a0 + (b - a0) / 2).isoformat()
        subs = [(job["start"], mid), (mid, job["end"])] if (b - a0).days > 20 else [(job["start"], job["end"])]
        sample = job.get("gprop") == "sample" and _yt_sample_days(a0, b)
        if sample:   # 큰 키워드: 하루 단위로 4일만 끝까지 세고 한 달로 늘려 추정(한 번 검색에 유튜브가 수백 개까지만 줘서 한 달을 다 셀 수 없음)
            subs = [(d.isoformat(), (d + dt.timedelta(1)).isoformat()) for d in sample]
        # 유튜브 검색은 한 달을 통째로 물으면 결과를 들쭉날쭉 일찍 끊음(같은 달 178↔262개) → 보름씩 두 번 물으면 훨씬 고르게 나옴
        for t, (sa, sb) in [(t, w) for t in groups for w in subs]:   # 표기가 여럿이면 한 번의 검색으로(요청 수 감소) — 너무 많으면(샤크닌자 29개) 유튜브가 검색을 망가뜨려 4개씩 나눠 검색
            token, pages, dry = None, 0, 0
            while True:
                for i in range(4):   # 한 페이지가 막혀도 그 페이지만 잠깐 쉬고 다시(전엔 한 번 막히면 그 달을 처음부터 다시 받아 거의 안 끝났음)
                    try:
                        vids, token = _ytw(youtube_web.search_page, t, sa, sb, token)
                        break
                    except youtube.YTError:
                        if i == 3:
                            if found:   # 받은 만큼은 저장하고 '한도 걸림'으로 표시
                                capped = 1
                                vids, token = [], None
                                break
                            raise
                        time.sleep((5, 20, 60)[i])
                pages += 1
                hit = 0
                for v in vids:   # 검색은 비슷한 단어도 끌고 오므로, 제목·설명·채널명에 키워드가 실제로 든 것만
                    if yt_hit(v["text"], terms):
                        hit += v["id"] not in found
                        found[v["id"]] = v
                dry = dry + 1 if hit == 0 else 0
                if not token or not vids or dry >= 2:   # 두 페이지 연속 관련 영상이 없으면 끝(뒤는 상관없는 영상뿐)
                    break
                gp = job.get("gprop")
                if pages >= {"deep": C.YT_WEB_MAX_PAGES, "deep2": C.YT_WEB_TOP_PAGES, "sample": 40}.get(gp, C.YT_WEB_FIRST_PAGES):
                    if gp == "sample":
                        break
                    capped = {"deep": 1, "deep2": 3}.get(gp, 2)   # 2 = 1차(얕게)에서 한도 → 나중에 깊게 다시, 3 = 상위 키워드 최대치에서도 한도
                    break
    except youtube.YTError as e:
        return _yt_fail(job, e)
    x("BEGIN")
    for v in found.values():   # 이미 있는 영상은 조회수만 갱신(댓글 수·정확한 게시일은 유지)
        x("INSERT INTO yt_videos(keyword_id,video_id,published,title,channel,views,likes,comments,updated_at) "
          "VALUES(?,?,?,?,?,?,0,0,?) ON CONFLICT(keyword_id,video_id) DO UPDATE SET "
          "views=excluded.views, title=excluded.title, channel=excluded.channel, updated_at=excluded.updated_at",
          (kid, v["id"], job["start"], v["title"], v["channel"], v["views"], now_iso()))
    n = len(found)
    if sample:   # 표본 4일 평균 × 그 달 날수(이번 달이면 지난 날수)
        n, capped = round(len(found) / len(sample) * (min(today(), b) - a0).days), 4
    x("INSERT OR REPLACE INTO yt_windows VALUES(?,?,?,?,?,?,?)",
      (kid, job["start"], job["end"], "done" if today() >= b else "open", n, capped, t0))
    x("COMMIT")
    _set(job, "done")
    if capped and capped != 4:   # 한도에 걸렸으면 같은 키워드의 다른 달도 표본 방식으로
        yt_equalize(kid)


def do_ytc(job):
    """키 없는 방식: 영상별 댓글 수·정확한 게시일을 조회수 많은 순으로 조금씩 받음."""
    kid = job["keyword_id"]
    stale = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=C.YT_COMMENT_STALE_DAYS)).isoformat(timespec="seconds")
    rows = q("SELECT video_id FROM yt_videos WHERE keyword_id=? AND (comments_at IS NULL OR comments_at<?) "
             "ORDER BY comments_at IS NOT NULL, substr(published,1,7) DESC, views DESC LIMIT ?", (kid, stale, C.YT_COMMENT_BATCH))
    try:
        for r in rows:
            d = _ytw(youtube_web.details, r["video_id"])
            x("UPDATE yt_videos SET comments=?, views=IFNULL(?,views), published=IFNULL(?,published), comments_at=? "
              "WHERE keyword_id=? AND video_id=?", (d["comments"], d["views"], d["published"], now_iso(), kid, r["video_id"]))
    except youtube.YTError as e:
        return _yt_fail(job, e)
    _snapshot(kid)
    _set(job, "done")
    # 유튜브 댓글 수는 더 이상 이어서 받지 않음


def _snapshot(kid):
    r = q("SELECT COUNT(*) n, IFNULL(SUM(views),0) v, IFNULL(SUM(comments),0) c FROM yt_videos WHERE keyword_id=?", (kid,))[0]
    x("INSERT OR REPLACE INTO yt_snapshots VALUES(?,?,?,?,?)", (kid, today().isoformat(), r["n"], r["v"], r["c"]))


def do_yt(job):
    kid, key = job["keyword_id"], yt_key()
    # 기본은 키 없는 방식. 그게 막혀 쉬는 동안에만 공식 API(무료 한도)로 대신 받음
    paused = autotune.PAUSE.get("youtube", 0) > time.time()
    if not key or not paused or state.get("yt_api_out", 0) > time.time():
        if paused:   # 쉬는 중인데 대신할 키도 없음 → 쉬는 시간 끝난 뒤로 미룸
            x("UPDATE jobs SET next_at=? WHERE kind='yt' AND status='queued' AND next_at<?", (autotune.PAUSE["youtube"],) * 2)
            return _set(job, "queued", "유튜브가 막아 쉬는 중", autotune.PAUSE["youtube"])
        return do_yt_web(job)
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
    a, b = dt.date.fromisoformat(job["start"]), dt.date.fromisoformat(job["end"])
    try:
        ids, token, pages, capped = [], None, 0, 0
        while True:
            page, token = youtube.search(key, youtube.query_for(terms), job["start"], job["end"], token)
            ids += page
            pages += 1
            if not token or not page:
                break
            if pages >= C.YT_MAX_PAGES:
                if (b - a).days > 1:    # 500개를 넘김 → 기간을 반으로 나눠 다시
                    mid = (a + dt.timedelta(days=(b - a).days // 2)).isoformat()
                    x("INSERT OR REPLACE INTO yt_windows VALUES(?,?,?,?,?,?,?)",
                      (kid, job["start"], job["end"], "split", None, 0, now_iso()))
                    for s, e in ((job["start"], mid), (mid, job["end"])):
                        _add(kid, "yt", 2, month=s[:7], start=s, end=e)
                    return _set(job, "done", "500개 초과 → 기간을 나눔")
                capped = 1
                break
        ids = list(dict.fromkeys(ids))
        kept = _yt_store(kid, key, ids, terms)
    except youtube.QuotaExceeded:   # 공식 API 하루 한도 소진 → 그날은 키 없는 방식만
        state["yt_api_out"] = time.time() + 6 * 3600
        return _set(job, "queued", "API 하루 한도 소진", time.time() + 60)
    except (youtube.KeyInvalid, youtube.YTError) as e:
        return _yt_fail(job, e)
    x("INSERT OR REPLACE INTO yt_windows VALUES(?,?,?,?,?,?,?)",
      (kid, job["start"], job["end"], "done" if today() >= b else "open", kept, capped, now_iso()))
    _set(job, "done")


def do_ytstats(job):
    """모든 영상의 조회수·댓글 수를 새로 받고, 오늘의 누적값을 기록."""
    kid, key = job["keyword_id"], yt_key()
    if not key:   # 키 없는 방식에서는 검색 때 받은 조회수로 오늘 누적값만 기록
        _snapshot(kid)
        return _set(job, "done")
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
    ids = [r["video_id"] for r in q("SELECT video_id FROM yt_videos WHERE keyword_id=?", (kid,))]
    try:
        _yt_store(kid, key, ids, terms)
    except (youtube.QuotaExceeded, youtube.KeyInvalid, youtube.YTError) as e:
        return _yt_fail(job, e)
    r = q("SELECT COUNT(*) n, IFNULL(SUM(views),0) v, IFNULL(SUM(comments),0) c FROM yt_videos WHERE keyword_id=?", (kid,))[0]
    x("INSERT OR REPLACE INTO yt_snapshots VALUES(?,?,?,?,?)", (kid, today().isoformat(), r["n"], r["v"], r["c"]))
    _set(job, "done")


# ── 레딧 전체 언급 (PullPush) ───────────────────────────────
def _pp(fn, *a):
    wait = state["pp_next"] - time.time()
    if wait > 0:
        time.sleep(min(wait, C.PULLPUSH_GAP))
    try:
        r = fn(*a)
        state["pp_streak"] = 0
        return r
    finally:
        state["pp_next"] = time.time() + C.PULLPUSH_GAP


def _coverage(kind):
    """아카이브가 어디까지 들어와 있는지(epoch). 12시간마다 다시 확인."""
    r = q("SELECT value, updated_at FROM meta WHERE key=?", (f"pp_cov_{kind}",))
    if r and time.time() - r[0]["updated_at"] < 12 * 3600:
        return int(r[0]["value"])
    cov = _pp(pullpush.latest, kind)
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"pp_cov_{kind}", str(cov), time.time()))
    return cov


def _epoch(iso):
    return int(dt.datetime.fromisoformat(iso).replace(tzinfo=dt.timezone.utc).timestamp())


def do_global(job):
    kid, kind, m = job["keyword_id"], job["term"], job["month"]
    a, b = (_epoch(d) for d in month_bounds(m))
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
    try:
        cov = _coverage(kind)
        if cov < a:
            return _set(job, "done", "아카이브에 아직 없는 달")
        seen, subs = set(), {}
        for t in terms:                      # 변형마다 검색하고, 같은 글·댓글은 한 번만 셈
            after = a - 1
            while True:
                page = _pp(pullpush.search, kind, t, after, b)
                new = [p for p in page if p[0] not in seen]
                for pid, _, sub in new:
                    seen.add(pid)
                    subs[sub] = subs.get(sub, 0) + 1
                if len(page) < 100:
                    break
                after = page[-1][1] - 1 if new else page[-1][1]
    except arctic.BadRequest as e:
        return _set(job, "failed", str(e)[:150])
    except arctic.SlowDown as e:
        # 막힌 동안 계속 두드리면 더 오래 막힘 → 레딧 전체 검색 작업을 통째로 미루고 다른 작업 진행
        state["pp_streak"] += 1
        wait = min(C.PULLPUSH_BLOCK_WAIT * 2 ** (state["pp_streak"] - 1), 3600)
        x("UPDATE jobs SET next_at=? WHERE kind='global' AND status IN ('queued','running')", (time.time() + wait,))
        return _set(job, "queued", f"{e} · {int(wait/60)}분 쉬고 재시도 {job['tries']+1}회", time.time() + wait, job["tries"] + 1)
    x("BEGIN")
    x("DELETE FROM global_counts WHERE keyword_id=? AND kind=? AND month=?", (kid, kind, m))
    for sub, n in subs.items():
        x("INSERT INTO global_counts VALUES(?,?,?,?,?)", (kid, kind, m, sub, n))
    x("INSERT OR REPLACE INTO global_months VALUES(?,?,?,?,?,?)",
      (kid, kind, m, "done" if cov >= b else "open", len(seen), now_iso()))
    x("COMMIT")
    _set(job, "done")


HANDLERS = {"tiktok": do_tiktok, "yt": do_yt, "ytc": do_ytc, "ytstats": do_ytstats, "global": do_global, "totals": do_totals, "trends": do_trends, "mention": do_mention, "discover": do_discover}


PIN_GEOS = ("US", "CA", "GB", "DE", "FR", "IT", "ES", "BR", "MX", "AR", "CO", "KR", "IN", "ID", "PH")   # 핀터레스트가 주는 나라(일본·호주·네덜란드 등은 안 줌)
PIN_GAP = 20   # 요청 사이 간격(초) — 핀터레스트는 빨리 두드리면 429


def do_pin(job):
    kid = job["keyword_id"]
    name = q("SELECT name FROM keywords WHERE id=?", (kid,))[0]["name"]
    terms = list(dict.fromkeys([name] + [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))]))[:4]
    pts, used = {}, None
    for t in terms:   # 핀터레스트가 아는 표기가 나올 때까지(대표 이름 먼저)
        try:
            pts = pinterest.fetch(t, job["geo"])
            autotune.record("pinterest", True)
        except pinterest.PinError as e:
            autotune.record("pinterest", False)
            wait = 1800 if "429" in str(e) else 600
            # 막히면 핀터레스트 대기 작업 전체를 쉬게 함(계속 두드리면 더 오래 막힘)
            x("UPDATE jobs SET next_at=? WHERE kind='pin' AND status='queued' AND next_at<?", (time.time() + wait,) * 2)
            return _set(job, "queued", f"핀터레스트 {e} · {wait // 60}분 뒤 재시도", time.time() + wait, job["tries"] + 1)
        time.sleep(PIN_GAP)
        if pts:
            used = t
            break
    if not pts:
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"pin_none:{kid}:{job['geo']}", "1", time.time()))
        if job["geo"] == "US":   # 미국에 없으면 다른 나라 대기분도 정리
            x("DELETE FROM jobs WHERE kind='pin' AND keyword_id=? AND geo!='US' AND status IN ('queued','hold')", (kid,))
        return _set(job, "done", "핀터레스트 자료 없음")
    x("BEGIN")
    x("DELETE FROM trends_w WHERE keyword_id=? AND gprop='pinterest' AND geo=?", (kid, job["geo"]))
    for w, v in pts.items():
        x("INSERT INTO trends_w VALUES(?,?,?,?,?,?,?)", (kid, "pinterest", job["geo"], w, v, 0, now_iso()))
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"pin_term:{kid}", used, time.time()))
    x("COMMIT")
    _set(job, "done", "")


HANDLERS["pin"] = do_pin
HANDLERS["scan"] = do_scan
HANDLERS["ipscan"] = do_ipscan
HANDLERS["ytday"] = do_ytday


def amz_word(c, t):
    """아마존 검색어 t 에 c 가 '단어로' 들어 있나. 무료 도구는 글자만 맞으면 다 줘서
    refa → prefab homes·metaphor refantazio 처럼 엉뚱한 검색어가 섞였음(12/21). 뒤에 s·es·'s 는 허용."""
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(c.lower()) + r"(?:s|es|'s)?(?![a-z0-9])", t.lower()))


def amz_cands(kid):
    name = q("SELECT name FROM keywords WHERE id=?", (kid,))[0]["name"]
    vs = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))]
    cands = []
    for t in [name] + vs:   # 이름 → 표기 순, 하이픈은 띄어쓰기로, 'japan'·'skincare' 같은 꼬리말은 떼고도 시도
        for c in (t, t.replace("-", " "), re.sub(r"\s+(japan|skincare|gym|official|brand)$", "", t.replace("-", " "))):
            c = c.strip().lower()
            if len(c) >= 3 and c not in cands:
                cands.append(c)
    return cands


def do_amz(job):
    kid = job["keyword_id"]
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"amz_try:{kid}", "", time.time()))   # 하루 한 번만 확인
    cands = amz_cands(kid)
    # 표기마다 검색어를 모아 합침(같은 검색어는 한 번만) — 샤크닌자처럼 제품군(닌자 에어프라이어·샤크 청소기)으로 찾는 브랜드도 다 잡히게
    terms, used = {}, []
    for c in cands[:30]:   # 제품군이 많은 브랜드(샤크닌자 등)도 다 합치게
        time.sleep(4)
        try:
            got = momentum.monthly(c)
        except Exception as e:
            return _set(job, "queued", f"아마존 검색량 오류: {type(e).__name__}", time.time() + 3600, job["tries"] + 1)
        if got:
            for t, ms in (getattr(momentum.monthly, "terms", {}) or {}).items():
                if amz_word(c, t):   # 글자만 겹치는 남의 검색어(prefab ← refa)는 뺌
                    terms.setdefault(t, ms)
                    if c not in used:
                        used.append(c)
            momentum.monthly.terms = {}   # 다 옮겼으면 놓아 줌(안 그러면 마지막 답이 다음 날까지 메모리에 남음)
    data = {}
    for ms in terms.values():
        for m, v in ms.items():
            data[m] = data.get(m, 0) + v
    c = ", ".join(used)
    if not data:
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"amz_none:{kid}", "none", time.time()))
        return _set(job, "done", "아마존 검색어 없음")
    import json as _j
    last = max(data)
    top = sorted(terms, key=lambda t: -sum(v for m, v in terms[t].items() if m >= str(int(last[:4]) - 1) + last[4:]))[:12]   # 최근 1년 많이 검색된 순 12개
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"amzterms:{kid}", _j.dumps({t: terms[t] for t in top}), time.time()))
    x("DELETE FROM trends_w WHERE keyword_id=? AND gprop='amazon' AND geo='US'", (kid,))
    for m, v in data.items():
        x("INSERT INTO trends_w VALUES(?,?,?,?,?,?,?)", (kid, "amazon", "US", m + "-01", v, 0, now_iso()))
    _set(job, "done", f"{len(data)}개월 ({c})")


HANDLERS["amz"] = do_amz


# 사이트별로 줄을 따로 세워 동시에 처리(같은 사이트 안에서는 여전히 한 번에 하나)
GROUPS = {
    "reddit": ("mention", "discover"),
    "reddtot": ("totals",),   # 전용 커뮤니티 총계(작은 곳은 직접 세서 오래 걸림) — 따로 돌려 언급 작업에 안 밀리게
    "reddits": ("scan",),
    "redditip": ("ipscan",),   # IP별 세기는 따로(통째 받기 줄이 길면 몇 시간 밀렸음)   # 통째 받기(무거움)는 따로 — 검색·총계 작업이 안 밀리게
    "redditc": ("mention",),   # 레딧 댓글 언급만(느림) — 글 수집과 따로 돌림
    "youtube": ("ytday", "yt", "ytc", "ytstats"),
    "etc": ("trends", "tiktok", "global"),
    "pin": ("pin", "amz"),
}


def _next(kinds=None, group=None):
    kinds = kinds or tuple(HANDLERS)
    if group == "reddits":
        r = q("SELECT j.* FROM jobs j LEFT JOIN krank k ON k.keyword_id=j.keyword_id WHERE j.status='queued' AND j.next_at<=? AND j.kind='scan' "
              "ORDER BY j.priority, j.month DESC, IFNULL(k.rank,9999), j.id LIMIT 1", (time.time(),))
        return dict(r[0]) if r else None
    if group in ("reddit", "redditc"):   # 레딧 글 줄은 댓글 작업 제외, 댓글 줄은 댓글 작업만
        cf = "j.term LIKE 'c:%'" if group == "redditc" else "(j.term IS NULL OR j.term NOT LIKE 'c:%')"
        now = time.time()
        ks = ",".join("?" * len(kinds))
        r = None
        if group == "reddit" and "mention" in kinds:
            state["rturn"] = state.get("rturn", 0) + 1
            if state["rturn"] % 2 == 1:   # 두 번에 한 번은 앞당기지 않은 통째 받기(앞당긴 건 통째 받기 줄이 맡음) → 다른 키워드도 계속 참
                r = q("SELECT j.* FROM jobs j LEFT JOIN krank k ON k.keyword_id=j.keyword_id WHERE j.status='queued' AND j.next_at<=? "
                      "AND j.kind='scan' AND j.priority>=0 ORDER BY j.priority, j.month DESC, IFNULL(k.rank,9999), j.id LIMIT 1", (now,))
            if not r and state["rturn"] % 2 == 0:   # 전용 커뮤니티 총계(몇 개 안 됨)가 언급 작업 뒤에 영영 밀리지 않게 먼저
                r = q("SELECT j.* FROM jobs j WHERE j.status='queued' AND j.next_at<=? AND j.kind='totals' "
                      "ORDER BY j.priority, j.id LIMIT 1", (now,))
            if not r and state["rturn"] % 2 == 0:
                r = q("SELECT j.* FROM jobs j LEFT JOIN krank k ON k.keyword_id=j.keyword_id "
                      f"WHERE j.status='queued' AND j.next_at<=? AND j.kind='mention' AND {cf} "
                      "ORDER BY j.priority, IFNULL(k.rank,9999), j.tries, j.month DESC, j.id LIMIT 1", (now,))
        if not r:
            r = q(f"SELECT j.* FROM jobs j LEFT JOIN krank k ON k.keyword_id=j.keyword_id "
                  f"WHERE j.status='queued' AND j.next_at<=? AND j.kind IN ({ks}) AND {cf} "
                  "ORDER BY j.priority, IFNULL(k.rank,9999), j.month DESC, j.id LIMIT 1", (now, *kinds))
        if not r:
            r = q(f"SELECT j.* FROM jobs j WHERE j.status='hold' AND j.next_at<=? AND j.kind IN ({ks}) AND {cf} "
                  "ORDER BY j.next_at, j.id LIMIT 1", (now, *kinds))
        return dict(r[0]) if r else None
    now = time.time()
    ks = ",".join("?" * len(kinds))
    r = None
    if "ytc" in kinds:
        state["turn"] = state.get("turn", 0) + 1
        if state["turn"] % 3 == 0:   # 세 번에 한 번은 유튜브 댓글 수(뒤로 밀려 영영 안 받아지는 일 방지)
            r = q("SELECT * FROM jobs WHERE status='queued' AND next_at<=? AND kind='ytc' ORDER BY id LIMIT 1", (now,))
    if not r and "mention" in kinds:
        # 레딧: 커뮤니티 고르기(discover)와 언급 수 세기(mention)를 번갈아 → 한쪽만 계속 돌지 않게
        state["rturn"] = state.get("rturn", 0) + 1
        if state["rturn"] % 2 == 0:
            r = q("SELECT j.* FROM jobs j LEFT JOIN krank k ON k.keyword_id=j.keyword_id "
                  "WHERE j.status='queued' AND j.next_at<=? AND j.kind='mention' "
                  "ORDER BY j.priority, IFNULL(k.rank,9999), j.tries, j.month DESC, j.id LIMIT 1", (now,))   # 중요한(인기·신고가) 키워드부터
    if not r:
        r = q(f"SELECT j.* FROM jobs j LEFT JOIN krank k ON k.keyword_id=j.keyword_id "
              f"WHERE j.status='queued' AND j.next_at<=? AND j.kind IN ({ks}) "
              "ORDER BY j.priority, IFNULL(k.rank,9999), j.month DESC, j.id LIMIT 1", (now, *kinds))
    if not r:
        r = q(f"SELECT * FROM jobs WHERE status='hold' AND next_at<=? AND kind IN ({ks}) "
              "ORDER BY next_at, id LIMIT 1", (now, *kinds))
    return dict(r[0]) if r else None


def describe(j):
    if j["kind"] == "amz":
        return "아마존 검색량(Momentum)"
    if j["kind"] == "ytday":
        return f"유튜브 {j['start']} 하루 업로드 세는 중"
    if j["kind"] == "ipscan":
        return f"r/{j['sub']} {j['month']} 글을 IP별로 세는 중"
    if j["kind"] == "scan":
        return f"r/{j['sub']} {j['month']} 글 통째로 받아 세는 중" + (f" (재시도 {j['tries']}회)" if j["tries"] else "")
    if j["kind"] == "mention":
        span = j["month"] if (j["start"], j["end"]) == month_bounds(j["month"]) else f"{j['start']}~{j['end']}"
        s = f"r/{j['sub']} '{j['term']}' {span} 언급 검색"
    elif j["kind"] == "tiktok":
        s = "틱톡 해시태그 통계"
    elif j["kind"] == "yt":
        s = f"유튜브 영상 검색 {j['start'][:7]}" + ("" if (j["start"], j["end"]) == month_bounds(j["start"][:7]) else f" ~ {j['end'][:7]}")
    elif j["kind"] == "ytc":
        s = "유튜브 댓글 수 받는 중"
    elif j["kind"] == "ytstats":
        s = "유튜브 조회수·댓글 수 갱신"
    elif j["kind"] == "global":
        s = f"레딧 전체 {'글' if j['term'] == 'submission' else '댓글'} {j['month']} 검색"
    elif j["kind"] == "totals":
        s = f"r/{j['sub']} 월별 총계"
    elif j["kind"] == "pin":
        s = f"핀터레스트 트렌드 {j['geo']}"
    elif j["kind"] == "trends":
        s = f"구글 트렌드 {j['gprop']}·{j['geo']}"
    else:
        s = "관련 서브레딧 찾기"
    return s + (f" (재시도 {j['tries']}회)" if j["tries"] else "")


MAX_ODD = 8   # 예상 못 한 오류가 이만큼 이어지면 그때 실패로(진짜 고장은 숨기지 않음)


def _again(job, e):
    """예상 못 한 오류: 바로 버리지 않고 간격을 늘려 다시."""
    t = job["tries"] + 1
    _set(job, "failed" if t >= MAX_ODD else "queued", f"{type(e).__name__}: {e} · {t}회"[:200], time.time() + min(6 * 3600, 60 * 3 ** t), t)


def loop(group="all", kinds=None):
    cur = state["running"]
    while True:
        job = None
        try:
            if group.startswith("redd") and outage_left():   # reddit·reddits·redditc·redditip·reddtot
                cur.pop(group, None)
                time.sleep(min(15, outage_left()))
                continue
            job = _next(kinds, group)
            if not job:
                cur.pop(group, None)
                time.sleep(2)
                continue
            job["status_before"] = job["status"]
            if not x("UPDATE jobs SET status='running' WHERE id=? AND status=?", (job["id"], job["status"])).rowcount:
                job = None
                continue   # 다른 줄이 먼저 가져감
            cur[group] = job
            HANDLERS[job["kind"]](job)
        except Exception as e:  # 예상 못 한 오류로 워커가 죽지 않게
            try:   # 열린 트랜잭션부터 되돌림(나중에 되돌리면 아래에서 적은 작업 상태까지 지워져 '받는 중'에 영영 머묾)
                x("ROLLBACK")
            except Exception:
                pass
            if not isinstance(e, arctic.Outage):
                print(f"worker {group}:", describe(job) if job else "", type(e).__name__, str(e)[:200], flush=True)
            for i in range(5):   # 이 저장까지 실패해도 줄이 죽지 않게
                try:
                    if job and isinstance(e, arctic.Outage):   # 작업 탓이 아님 → 실패 횟수 그대로 대기로
                        _set(job, "queued", OUT_MSG)
                    elif job:
                        _again(job, e)
                    break
                except Exception:
                    time.sleep(5)
            time.sleep(2)


def start():
    autotune.start()
    state["running"] = {}
    for group, kinds in GROUPS.items():
        threading.Thread(target=loop, args=(group, kinds), daemon=True, name=f"worker-{group}").start()
