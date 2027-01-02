import base64
import calendar
import datetime as dt
from datetime import datetime, timezone
import csv
import gzip
import hashlib
import io
import inspect
import json
import os
import traceback
from pathlib import Path
import secrets
import threading
import time
import requests
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config as C
from . import autotune, cache, db, discover, joint, mem, other, seed, spike, tg, variants, worker
from .db import q, x
from .sources import arctic, youtube


@asynccontextmanager
async def lifespan(app):
    db.init()
    seed.load()   # seed/ 폴더의 키워드·틱톡 과거 추이를 채움
    other.init()   # 기타 지표(스팀 신작·AI 비중, 로블록스 신작·브레이크아웃): seed 로 첫 값, 이후 12시간마다 자동 갱신
    cache.init_db()
    from . import topics
    topics.init()
    joint.init()
    cache.setup(build, _info, _lite, [inspect.getsource(f) for f in (
        build, title_months, _info, _lite, _metrics, base_alerts, _highs, momentum, _wk_mom, worker.reddit_terms, worker.covered, spike.lone_spikes)])
    cache.load()   # 저장해 둔 화면 자료 → 서버를 새로 올려도 바로 보여 줌
    threading.Thread(target=_hot_loop, daemon=True, name="hot").start()   # 첫 화면 표들을 미리 만들어 둠
    mem.start()   # 읽은 파일이 메모리에 쌓이면 비움(메모리 요금)
    box = {}
    threading.Thread(target=_boot, args=(box,), daemon=True, name="boot").start()   # 정리·대기열 채우기(20초쯤)를 기다리지 않고 화면부터 엶
    yield
    if box.get("sched"):
        box["sched"].shutdown(wait=False)


def _boot(box):
    try:
        _boot_run(box)
    except Exception:   # 예전엔 여기서 실패하면 서버가 안 켜져 레일웨이가 다시 띄웠음 → 똑같이
        traceback.print_exc()
        os._exit(1)


def _boot_run(box):
    other.start()
    try:   # 더우인 지수: DataXAPI로 받아 둔 응답을 주간 값으로(추가 호출 없음)
        from . import dataxapi
        print("douyin import", dataxapi.import_saved(), flush=True)
    except Exception as e:
        print("douyin import 실패", e, flush=True)
    from . import douyin_tags; douyin_tags.start()   # 더우인 화제 누적 조회수, 하루 1번
    from . import douyin_brand; douyin_brand.start(_pack)   # 더우인 업종별 브랜드 순위(주간), 하루 1번
    from . import dyget; dyget.start()   # 더우인 검색 지수, Apify 무료 크레딧으로 저절로 받음
    from . import douyin_index; douyin_index.start()   # 抖音指数 로그인 쿠키(DOUYIN_COOKIE) 확인, 6시간마다
    from . import tg_douyin; tg_douyin.start()   # 더우인 차트 사진을 텔레그램으로(한 묶음에 한 번만)
    from . import monid; monid.start()   # 모니드 무료 소셜 API(레딧·틱톡·유튜브 글)
    from . import gmaps; gmaps.start()   # 구글 지도 매장 리뷰 시험(에이피파이 무료 크레딧)
    from . import monid_paid; monid_paid.start()   # 유료 시계열 시험(합계 0.70달러까지)
    if not C.PULLPUSH_ENABLED:
        x("DELETE FROM jobs WHERE kind='global' AND status!='done'")
    # 범위 축소: 유튜브는 YT_WEB_START부터, 레딧 댓글 언급은 최근 COMMENT_MONTHS개월만 — 범위 밖 대기 작업 정리
    full = "(SELECT CAST(substr(key,6) AS INTEGER) FROM meta WHERE key LIKE 'full:%')"
    x(f"DELETE FROM jobs WHERE kind='yt' AND status!='done' AND start<? AND keyword_id NOT IN {full}",
      (C.YT_WEB_START + "-01",))
    x(f"DELETE FROM jobs WHERE kind='mention' AND term NOT LIKE 'c:%' AND status!='done' AND start<? "
      f"AND keyword_id NOT IN {full}", (C.MENTION_POST_START + "-01",))
    x(f"DELETE FROM jobs WHERE kind='mention' AND term LIKE 'c:%' AND status!='done' AND start<? "
      f"AND keyword_id NOT IN {full}", (worker.all_months()[-C.COMMENT_MONTHS] + "-01",))
    # 언급 커뮤니티가 아직 하나도 없는 키워드는 선별을 맨 앞에서(이게 끝나야 언급 차트가 생김), 재선별은 뒤로
    x("UPDATE jobs SET priority=CASE WHEN keyword_id IN (SELECT keyword_id FROM subreddits WHERE kind='mention') "
      "THEN 4 ELSE 1 END WHERE kind='discover' AND status IN ('queued','hold')")
    for (g, r), pr in worker.TREND_PRIO.items():
        x("UPDATE jobs SET priority=? WHERE kind='trends' AND gprop=? AND geo=? AND status IN ('queued','hold')", (pr, g, r))
    x("UPDATE jobs SET priority=5 WHERE kind='mention' AND term LIKE 'c:%' AND status IN ('queued','hold')")
    x("DELETE FROM jobs WHERE kind='tiktok' AND status!='done'")   # 매일 누적 기록은 안 함
    x("DELETE FROM jobs WHERE kind='ytstats' AND status!='done'")   # 유튜브 매일 누적 기록도 안 함
    # 구글 트렌드 대기열: 전세계(WW) 주간 → 일본 → 미국·월별 → 쇼핑 순(새 키워드 가산점 -10은 유지)
    x("""UPDATE jobs SET priority=(CASE
          WHEN month='W' AND geo='WW' AND gprop='web' THEN 0
          WHEN month='W' AND geo='WW' THEN 1
          WHEN month='W' AND geo='JP' THEN 1
          WHEN month='W' AND gprop='froogle' THEN 4
          WHEN month='W' THEN 3 ELSE 6 END) + (CASE WHEN priority<0 THEN -10 ELSE 0 END)
        WHERE kind='trends' AND status IN ('queued','hold')""")
    x("DELETE FROM jobs WHERE kind='ytc' AND status!='done'")   # 유튜브 댓글 수는 수집하지 않음
    # 글 언급 기준이 바뀌면(제목만 → 제목+본문) 이전 집계를 지우고 다시 셈
    if (q("SELECT value FROM meta WHERE key='mention_field'") or [{"value": "title"}])[0]["value"] != C.MENTION_FIELD:
        x("DELETE FROM mention_windows WHERE term NOT LIKE 'c:%'")
        x("DELETE FROM jobs WHERE kind='mention' AND term NOT LIKE 'c:%' AND status!='done'")
        x("INSERT OR REPLACE INTO meta VALUES('mention_field',?,?)", (C.MENTION_FIELD, time.time()))
    # '새 키워드 우선'은 추가 후 6시간까지만 → 지난 키워드의 앞당김은 되돌림(중요도 순서가 먹히게)
    x("UPDATE jobs SET priority=priority+10 WHERE priority<0 AND status IN ('queued','hold') AND keyword_id IN "
      "(SELECT id FROM keywords WHERE created_at < ?)", ((datetime.now(timezone.utc) - __import__('datetime').timedelta(hours=6)).isoformat(),))
    # 지금 쓰지 않는 검색어의 대기 작업 정리
    used = set()
    for k in q("SELECT id FROM keywords"):
        used.update(worker.reddit_terms(k["id"]))
    for r in q("SELECT DISTINCT term FROM jobs WHERE kind='mention' AND status!='done' AND term NOT LIKE 'c:%'"):
        if r["term"] not in used:
            x("DELETE FROM jobs WHERE kind='mention' AND status!='done' AND term=?", (r["term"],))
    # 거대 커뮤니티는 제목만 검색하도록 바뀜 → 그 커뮤니티의 본문 기준 집계는 지우고 다시(한 번만)
    if not q("SELECT 1 FROM meta WHERE key='giant_title_v1'"):
        gs = list(C.GIANT_SUBS)
        x(f"DELETE FROM mention_windows WHERE term NOT LIKE 'c:%' AND lower(sub) IN ({','.join('?'*len(gs))})", gs)
        x(f"DELETE FROM jobs WHERE kind='mention' AND status!='done' AND lower(sub) IN ({','.join('?'*len(gs))})", gs)
        x("INSERT OR REPLACE INTO meta VALUES('giant_title_v1','1',?)", (time.time(),))
    # 세포라·얼타·beauty·MakeupAddiction은 제목만 세면 본문 언급(실제의 1/3~1/4)이 빠짐 → 제목+본문으로 다시(한 번만)
    if not q("SELECT 1 FROM meta WHERE key='fulltext_v2'"):
        fs = ["sephora", "ulta", "beauty", "makeupaddiction"]
        x(f"DELETE FROM mention_windows WHERE term NOT LIKE 'c:%' AND lower(sub) IN ({','.join('?'*len(fs))})", fs)
        x(f"DELETE FROM jobs WHERE kind='mention' AND term NOT LIKE 'c:%' AND status!='done' AND lower(sub) IN ({','.join('?'*len(fs))})", fs)
        x("INSERT OR REPLACE INTO meta VALUES('fulltext_v2','1',?)", (time.time(),))
    # 레딧 글 검색이 막힌 큰 커뮤니티: 통째로 받아 직접 세기로 전환(뷰티 먼저)
    if not q("SELECT 1 FROM meta WHERE key='bulk_v1'"):
        beauty = ["MakeupAddiction", "beauty", "Sephora", "BeautyGuruChatter", "SkincareAddiction", "AsianBeauty", "30PlusSkinCare",
                  "Ulta", "koreanskincare", "KoreanBeauty", "kbeauty", "SkincareAddictionLux", "IndianSkincareAddicts", "AusSkincare"]
        rest = ["food", "BuyItForLife", "japan", "frugalmalefashion", "japanlife", "streetwear", "JapanTravel", "JapanTravelTips",
                "OUTFITS", "Sneakers", "Costco", "malefashionadvice", "ramen", "JapaneseFood", "KoreanFood", "femalefashionadvice",
                "Cooking", "funkopop", "Watches", "Flipping", "toys", "ThriftStoreHauls", "actionfigures", "snacking", "TalesFromYourServer"]
        for prio, group in ((0, beauty), (1, rest)):
            for sb in group:
                r = q("SELECT keyword_id, name FROM subreddits WHERE kind='mention' AND lower(name)=lower(?) LIMIT 1", (sb,))
                if r:
                    worker.make_bulk(r[0]["name"], r[0]["keyword_id"], prio)
        x("INSERT OR REPLACE INTO meta VALUES('bulk_v1','1',?)", (time.time(),))
    # 통째 받기 순서: 특정 키워드 우선 해제, 무거운 커뮤니티는 맨 뒤
    if not q("SELECT 1 FROM meta WHERE key='scanorder_v1'"):
        x("UPDATE jobs SET priority=2 WHERE kind='scan' AND status IN ('queued','hold')")
        hv = sorted(worker.HEAVY_SUBS)
        x(f"UPDATE jobs SET priority=4 WHERE kind='scan' AND status IN ('queued','hold') AND lower(sub) IN ({','.join('?'*len(hv))})", hv)
        x("INSERT OR REPLACE INTO meta VALUES('scanorder_v1','1',?)", (time.time(),))
    x("UPDATE jobs SET priority=-25 WHERE kind='scan' AND month=? AND status IN ('queued','hold')", (worker.all_months()[-1],))   # 이번 달 먼저
    # 큰 커뮤니티(제목만 세던 곳) 중 통째로 받는 곳: 본문까지 다시 셈
    if not q("SELECT 1 FROM meta WHERE key='fullscan_v1'"):
        for r in q("SELECT key FROM meta WHERE key LIKE 'bulk:%'"):
            sb = r["key"][5:]
            if sb not in C.GIANT_SUBS:
                continue
            row = q("SELECT keyword_id, name FROM subreddits WHERE kind='mention' AND lower(name)=? LIMIT 1", (sb,))
            if not row:
                continue
            x("DELETE FROM mention_windows WHERE lower(sub)=? AND term NOT LIKE 'c:%'", (sb,))
            x("DELETE FROM jobs WHERE kind='scan' AND lower(sub)=? AND status IN ('queued','hold')", (sb,))
            x("DELETE FROM meta WHERE key LIKE ?", (f"scanp:{sb}:%",))
            worker.enqueue_scans(row[0]["name"], row[0]["keyword_id"], -20 if sb in ("skincareaddiction", "asianbeauty") else 2)
        x("INSERT OR REPLACE INTO meta VALUES('fullscan_v1','1',?)", (time.time(),))
    # 봇 안내 댓글(AsianBeauty: '메디큐브 언급 글 삭제됨')이 댓글 수에 섞였던 곳 → 다시 셈
    if not q("SELECT 1 FROM meta WHERE key='botfix_v1'"):
        x("DELETE FROM mention_windows WHERE term LIKE 'c:%' AND lower(sub)='asianbeauty'")
        x("INSERT OR REPLACE INTO meta VALUES('botfix_v1','1',?)", (time.time(),))
    # 댓글: 여러 달짜리 대기 작업은 지우고 달 단위로 다시(아래 enqueue에서)
    x("DELETE FROM jobs WHERE kind='mention' AND term LIKE 'c:%' AND status IN ('queued','hold') AND julianday(end)-julianday(start) > 40")
    # 댓글은 대표 검색어 하나만: 그 밖의 댓글 검색 대기분 정리
    for k in q("SELECT id FROM keywords"):
        rt = worker.reddit_terms(k["id"])
        if len(rt) > 1:
            ph = ",".join("?" * (len(rt) - 1))
            x(f"DELETE FROM jobs WHERE keyword_id=? AND kind='mention' AND status!='done' AND term IN ({ph})",
              (k["id"], *["c:" + t for t in rt[1:]]))
    for sb in ("makeupaddiction", "skincareaddiction", "sephora", "beautyguruchatter", "beauty"):   # 예전에 댓글 제외했던 곳 → 다시 셈
        if sb not in C.COMMENT_SKIP_SUBS:
            x("DELETE FROM meta WHERE key=?", (f"nocomment:{sb}",))
    for sb in C.COMMENT_SKIP_SUBS:   # 댓글 검색이 안 되는 초대형 커뮤니티: 댓글 작업 정리 + 다시 안 넣게 표시
        x("INSERT OR IGNORE INTO meta VALUES(?,?,?)", (f"nocomment:{sb}", "1", time.time()))
        x("DELETE FROM jobs WHERE kind='mention' AND term LIKE 'c:%' AND lower(sub)=? AND status!='done'", (sb,))
    if not C.MENTION_COMMENTS:   # 댓글 언급 검색 대기분 정리(글 언급에 집중)
        ck = list(C.COMMENT_KEYWORDS) or [""]
        x(f"DELETE FROM jobs WHERE kind='mention' AND term LIKE 'c:%' AND status!='done' "
          f"AND keyword_id NOT IN (SELECT id FROM keywords WHERE name IN ({','.join('?' * len(ck))}))", ck)
    worker.revive()   # 상대 서버 장애·DB 잠김으로 멈췄던 작업을 다시 대기로(장애가 이어지면 worker 가 통째로 쉼)
    if not C.AUTO_DISCOVER:
        x("DELETE FROM jobs WHERE kind='discover' AND status IN ('queued','hold')")
    x("UPDATE jobs SET status='queued', next_at=0, tries=0 WHERE kind='yt' AND status='hold'")
    # 구글 트렌드: 새로 켜지면 밀어 둔 대기분을 한 건 보내 봄(막혀서 쉬던 중이면 남은 시간을 마저 쉼). 요청 간격은 재시작해도 지킴
    tr_at = q("SELECT MAX(next_at) t FROM jobs WHERE kind='trends' AND status IN ('queued','hold')")[0]["t"] or 0
    x("UPDATE jobs SET next_at=0, tries=0 WHERE kind='trends' AND status IN ('queued','hold')")
    # 구글 대기분은 비우고 아래 enqueue_keyword 가 '지금 꼭 필요한 것'만 다시 넣음(주기 규칙을 바꿔도 묵은 대기분이 줄을 막지 않게).
    # 손으로 앞당긴 것(-20)은 남김. 'running' 은 재시작 때 없음.
    x("DELETE FROM jobs WHERE kind='trends' AND status IN ('queued','hold') AND priority>-20")
    tb = q("SELECT value FROM meta WHERE key='trends_blocks'")
    blocked = bool(tb) and tb[0]["value"] != "0" and tr_at > time.time()   # 구글이 막아 쉬던 중에 재시작 → 남은 시간을 마저 쉼(바로 두드리면 더 오래 막힘)
    if not blocked:
        x("INSERT OR REPLACE INTO meta VALUES('trends_blocks','0',?)", (time.time(),))
    # 레딧 글: 해마다 따로 묻던 대기 작업을 지우고 여러 해를 한 번에 묻는 작업으로 다시 넣음
    x("DELETE FROM jobs WHERE kind='mention' AND term NOT LIKE 'c:%' AND status='queued' AND tries=0 "
      "AND julianday(end)-julianday(start) BETWEEN 300 AND 400")   # 틱톡 해시태그 일일 기록은 그만둠(의미 없음)
    # 레딧 댓글: 달마다 따로 묻던 대기 작업을 지우고, 빈 달 구간을 한 번에 묻는 작업으로 다시 넣음(요청 수 대폭 감소)
    x("DELETE FROM jobs WHERE kind='mention' AND term LIKE 'c:%' AND status IN ('queued','hold') "
      "AND julianday(end)-julianday(start)<=31")
    x("DELETE FROM jobs WHERE kind='mention' AND term LIKE 'c:%' AND status='queued' AND tries=0")
    if not C.MENTION_MULTIYEAR:   # 여러 해짜리 대기분은 지우고 해 단위로 다시
        x("DELETE FROM jobs WHERE kind='mention' AND status IN ('queued','hold') AND julianday(end)-julianday(start)>400")   # 해마다 나뉜 댓글 대기분도 합쳐서 다시
    x("DELETE FROM meta WHERE key LIKE 'pin_none:%' AND key NOT LIKE 'pin_none:%:%'")
    x("DELETE FROM jobs WHERE kind='pin' AND status='done' AND msg LIKE '%자료 없음%'")
    # 핀터레스트: 미국에 자료가 없는 키워드의 다른 나라 대기분은 지움(헛요청이 줄을 막아 업데이트가 밀림)
    x("DELETE FROM jobs WHERE kind='pin' AND geo!='US' AND status IN ('queued','hold') AND keyword_id IN "
      "(SELECT CAST(substr(key,10,length(key)-12) AS INTEGER) FROM meta WHERE key LIKE 'pin_none:%:US')")
    if not q("SELECT 1 FROM meta WHERE key='amzfix:v1'"):   # 한 번만: 글자만 겹치는 아마존 검색어가 섞인 키워드는 지우고 다시 받음
        bad = []
        for k in q("SELECT id, name FROM keywords"):
            r = q("SELECT value FROM meta WHERE key=?", (f"amzterms:{k['id']}",))
            ts = list(json.loads(r[0]["value"]).keys()) if r else []
            cs = worker.amz_cands(k["id"])
            if any(not any(worker.amz_word(c, t) for c in cs) for t in ts):
                bad.append(k["name"])
                x("DELETE FROM trends_w WHERE keyword_id=? AND gprop='amazon'", (k["id"],))
                x("DELETE FROM meta WHERE key IN (?,?,?)", (f"amzterms:{k['id']}", f"amz_try:{k['id']}", f"amz_none:{k['id']}"))
        x("INSERT OR REPLACE INTO meta VALUES('amzfix:v1',?,?)", (json.dumps(bad, ensure_ascii=False), time.time()))
        print("amzfix: 다시 받을 키워드", bad, flush=True)
    for k in q("SELECT id FROM keywords"):   # 새로 생긴 수집 항목이 있으면 기존 키워드에도 채움
        worker.enqueue_keyword(k["id"])
    # 사용자가 먼저 보고 싶어 한 키워드의 전세계 주간 자료를 이 순서로 맨 앞에(12/22). 요청 간격은 그대로
    for i, n in enumerate(("la roche posay", "loreal", "lancome", "nivea")):
        x("UPDATE jobs SET priority=? WHERE kind='trends' AND gprop='web' AND geo='WW' AND month='W' AND status='queued' "
          "AND keyword_id=(SELECT id FROM keywords WHERE name=?)", (-19 + i, n))
    from . import topics
    try:
        topics.forgive()
        topics.recheck()   # 이미 주제로 바꾼 것도 지금 검사 기준으로 다시 봄
    except Exception as e:
        print("topics recheck:", type(e).__name__, e, flush=True)
    joint.fill_all()   # 줄을 기다리는 키워드는 크기 비교로 받아 둔 같은 구글 값으로 먼저 채움
    from . import topics
    topics.enqueue()   # 검색어 자료를 주제로 바꿀 줄을 먼저 세운 뒤 수집 시작(순서대로 나가게)
    x("UPDATE jobs SET next_at=? WHERE kind='trends' AND status='queued'", (tr_at if blocked else min(tr_at, time.time() + autotune.gap("trends")),))
    worker.start()
    topics.start()   # 새 키워드의 구글 '주제' 찾기
    sched = BackgroundScheduler()
    sched.add_job(worker.daily_refresh, "cron", hour=C.DAILY_HOUR, minute=10)
    sched.add_job(refresh_rank, "interval", hours=1)
    sched.add_job(tg_job, "interval", minutes=10)   # 신고가는 잡히자마자 기록·알림
    sched.add_job(worker.refresh_current, "cron", hour="0,6,12,18", minute=40)
    sched.add_job(worker.ytday_enqueue, "cron", hour="0,12", minute=15)   # 유튜브 하루 업로드 수(이틀 전 하루치)
    threading.Thread(target=worker.ytday_enqueue, kwargs={"backfill": 30}, daemon=True).start()
    sched.add_job(discover.src_gdaily, "cron", hour=9, minute=5)   # '지금 뜨는 검색어'는 매일 모아 둠(한 주에 여러 날 나온 것만 후보)
    sched.add_job(discover.run, "cron", day_of_week="sun", hour=18, minute=20)   # 추가 후보: 매주(한국 월요일 아침 전에 끝나게)
    sched.add_job(worker.ip_enqueue, "cron", hour="3,15", minute=25)   # 전용 커뮤니티 IP별 글 수(이번 달·지난 달 다시)
    threading.Thread(target=worker.ip_enqueue, daemon=True).start()
    cache.start()   # 새 자료가 온 키워드만 뒤에서 다시 계산
    threading.Thread(target=refresh_rank, daemon=True).start()
    threading.Thread(target=tg_job, daemon=True).start()
    threading.Thread(target=worker.refresh_current, daemon=True).start()   # 재시작해도 이번 달 숫자가 오래 묵지 않게
    sched.start()
    box["sched"] = sched
    print("boot: 준비 끝", flush=True)


app = FastAPI(lifespan=lifespan)
# JSON 응답 압축(보통 1/5~1/10). Railway 나가는 전송량(egress) 비용을 줄인다.
app.add_middleware(GZipMiddleware, minimum_size=1000)


# 공개 주소에 올릴 때: 환경변수 KT_PASSWORD 를 넣으면 비밀번호를 물어봄(아이디는 아무거나)
PASSWORD = os.environ.get("KT_PASSWORD", "")


@app.middleware("http")
async def auth(request, call_next):
    if PASSWORD:
        try:
            given = base64.b64decode(request.headers.get("authorization", "")[6:]).decode().split(":", 1)[1]
        except Exception:
            given = None
        if given is None or not secrets.compare_digest(given, PASSWORD):
            return Response("비밀번호 필요", 401, {"WWW-Authenticate": 'Basic realm="keyword-tracker"'})
    r = await call_next(request)
    if request.method not in ("GET", "HEAD"):   # 키워드를 더하거나 고치면 미리 만들어 둔 표를 버리고 다시 만듦
        _HOT_N[0] += 1
        _HOT.clear()
    return r


class Static(StaticFiles):
    """그림·글꼴은 브라우저가 1년 저장(내용이 바뀌면 파일 이름을 바꿀 것: icon-64, mark-204, 42dot-ui-1)."""
    def file_response(self, full_path, *a, **k):
        r = super().file_response(full_path, *a, **k)
        r.headers["Cache-Control"] = "public, max-age=31536000, immutable" if str(full_path).endswith((".woff2", ".webp", ".png")) else "no-cache"
        return r


app.mount("/static", Static(directory=C.ROOT / "static"), name="static")


# ── 미리 압축해 둔 답: 누가 열 때마다 다시 만들고 다시 압축하지 않음 ──
def _pack(raw, old=None):
    """old: 먼저 만들어 둔 것 — 내용이 같으면 다시 압축하지 않고 그대로 씀."""
    tag = f'"{hashlib.sha1(raw).hexdigest()[:16]}"'
    return old if old and old[1] == tag else (gzip.compress(raw, 9), tag)


def _packed(request, gz, tag, media):
    """그대로면 304(내용 없이 '안 바뀜'), 아니면 압축한 그대로."""
    h = {"ETag": tag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
    if tag in request.headers.get("if-none-match", ""):   # 중간에서 W/ 를 앞에 붙이기도 하므로 == 가 아니라 in
        return Response(status_code=304, headers=h)
    if "gzip" not in request.headers.get("accept-encoding", ""):
        return Response(gzip.decompress(gz), media_type=media, headers=h)
    return Response(gz, media_type=media, headers={**h, "Content-Encoding": "gzip"})


def _shell(name, on=""):
    """화면 파일의 <!--TOP--> 자리에 공통 머리글·탭(static/top.html)을 넣음. on: 지금 탭(없으면 화면이 스스로 표시)."""
    d = C.ROOT / "static"
    top = (d / "top.html").read_text("utf8").strip()
    if on:
        top = top.replace(f'data-p="{on}"', f'data-p="{on}" class="on" aria-current="page"')
    html = (d / f"{name}.html").read_text("utf8").replace("<!--TOP-->", top)
    if "common/motion.js" not in html:   # 쇼군 공통 움직임. 새 화면을 만들며 태그를 빠뜨려도 늘 붙게 함
        html = html.replace("</head>", '<script async src="https://shogun-cb.github.io/common/motion.js"></script></head>', 1)
    return _pack(html.encode())


_PAGE = _shell("index", "home")
_DOUYIN = _shell("douyin")
_SW = _pack((C.ROOT / "static" / "sw.js").read_bytes())


@app.get("/")
def index(request: Request):
    return _packed(request, *_PAGE, "text/html; charset=utf-8")


@app.get("/sw.js")
def sw(request: Request):
    """화면 틀을 브라우저에 저장하는 서비스 워커(static/sw.js). 사이트 전체에 걸리려면 주소가 맨 위여야 함."""
    return _packed(request, *_SW, "text/javascript; charset=utf-8")


_HOT_N = [0]   # 고칠 때마다 +1: 고치기 전에 만들기 시작한 표가 뒤늦게 덮어쓰지 않게
_HOT = {}   # 이름 → (압축본, 꼬리표). 화면을 열면 늘 부르는 표 3개를 1분마다 뒤에서 새로 만듦


def _hot_make(name):
    n = _HOT_N[0]
    v = {"keywords": keywords, "alerts": alerts, "high_log": high_rows}[name]()
    p = _pack(json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode(), _HOT.get(name))
    if n == _HOT_N[0]:
        _HOT[name] = p
    return p


def _hot(request, name):
    return _packed(request, *(_HOT.get(name) or _hot_make(name)), "application/json")


def _hot_loop():
    while True:
        for n in ("keywords", "alerts", "high_log"):
            try:
                _hot_make(n)
            except Exception as e:
                print("hot:", n, type(e).__name__, e, flush=True)
        try:
            _alerts_save()
        except Exception as e:
            print("alerts save:", type(e).__name__, e, flush=True)
        time.sleep(60)


# ── 1) 키워드 입력 → 후보 ─────────────────────────────────
class SuggestIn(BaseModel):
    keyword: str


@app.post("/api/suggest")
def suggest(body: SuggestIn):
    sug = variants.suggest(body.keyword)
    if not sug:
        raise HTTPException(400, "키워드를 입력하세요")
    vs = [t for t, _ in sug]
    names = {v.replace(" ", "").replace("-", "") for v in vs}
    subs, seen, err = [], set(), ""
    for prefix in sorted({min(names, key=len)}):
        for attempt in range(3):  # 가끔 422가 나서 몇 번 다시 시도
            try:
                for s in arctic.find_subreddits(prefix):
                    if s["name"].lower() not in seen:
                        seen.add(s["name"].lower())
                        s["exact"] = s["name"].lower() in names
                        subs.append(s)
                err = ""
                break
            except Exception as e:
                err = f"서브레딧 검색 실패: {e}"
                time.sleep(4)
    subs.sort(key=lambda s: (-s["exact"], -s["subscribers"]))
    return {"variants": vs, "checked": [t for t, c in sug if c], "subs": subs, "error": err}


class KeywordIn(BaseModel):
    name: str
    variants: list[str]
    own_subs: list[str] = []
    mention_subs: list[str] = []


def _clean_sub(s):
    return s.strip().removeprefix("/").removeprefix("r/").strip()


def _same_sub(kid, s):
    """레딧 이름은 대소문자 구분이 없음 → 이미 있는 이름(r/Seiko)이 있으면 그 이름을 씀(r/seiko 중복 방지)."""
    r = q("SELECT name FROM subreddits WHERE keyword_id=? AND lower(name)=lower(?)", (kid, s))
    return r[0]["name"] if r else s


@app.post("/api/keywords")
def create_keyword(body: KeywordIn):
    name = body.name.strip().lower()
    terms = [t.strip().lower() for t in body.variants if t.strip()]
    if not name or not terms:
        raise HTTPException(400, "키워드와 변형을 하나 이상 고르세요")
    x("INSERT OR IGNORE INTO keywords(name,created_at) VALUES(?,?)", (name, worker.now_iso()))
    kid = q("SELECT id FROM keywords WHERE name=?", (name,))[0]["id"]
    old = {r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))}
    if old and old != set(terms):   # 표기가 바뀌면 유튜브는 처음부터 다시(검색어가 달라 예전 창은 틀린 값), 구글 트렌드도 곧바로 다시
        x("DELETE FROM yt_windows WHERE keyword_id=?", (kid,))
        x("DELETE FROM yt_videos WHERE keyword_id=?", (kid,))
        x("DELETE FROM jobs WHERE keyword_id=? AND kind IN ('yt','trends') AND status!='done'", (kid,))
    x("DELETE FROM variants WHERE keyword_id=?", (kid,))
    for t in terms:
        x("INSERT OR IGNORE INTO variants VALUES(?,?)", (kid, t))
    # 뺀 변형의 남은 검색 작업은 취소
    x(f"DELETE FROM jobs WHERE keyword_id=? AND kind='mention' AND status!='done' "
      f"AND term NOT IN ({','.join('?' * len(terms) * 2)})", (kid, *terms, *("c:" + t for t in terms)))
    for kind, subs in (("own", body.own_subs), ("mention", body.mention_subs)):
        for s in filter(None, map(_clean_sub, subs)):
            x("INSERT OR REPLACE INTO subreddits VALUES(?,?,?)", (kid, _same_sub(kid, s), kind))
    worker.enqueue_keyword(kid)
    if body.own_subs and (C.AUTO_DISCOVER or not q("SELECT 1 FROM subreddits WHERE keyword_id=? AND kind='mention'", (kid,))):
        worker._add(kid, "discover", 0)   # 새 키워드라 언급 커뮤니티가 없을 때만 자동 선별
    return {"id": kid}


class SubsIn(BaseModel):
    subs: list[str]


@app.post("/api/keywords/{kid}/mention_subs")
def add_mention_subs(kid: int, body: SubsIn):
    for s in filter(None, map(_clean_sub, body.subs)):
        x("INSERT OR IGNORE INTO subreddits VALUES(?,?,'mention')", (kid, _same_sub(kid, s)))
        x("DELETE FROM candidates WHERE keyword_id=? AND lower(name)=lower(?)", (kid, s))
    # 언급 커뮤니티가 생겼으니 자동 선별은 뒤로(언급 수 세기가 먼저)
    x("UPDATE jobs SET priority=4 WHERE keyword_id=? AND kind='discover' AND status IN ('queued','hold')", (kid,))
    worker.enqueue_keyword(kid)
    return {"ok": True}


@app.post("/api/keywords/{kid}/own_subs")
def add_own_subs(kid: int, body: SubsIn):
    """전용 커뮤니티(글 수 전체를 셈)로 추가 — 언급으로 들어가 있던 건 전용으로 바꿈."""
    for s in filter(None, map(_clean_sub, body.subs)):
        s = _same_sub(kid, s)
        x("INSERT OR REPLACE INTO subreddits VALUES(?,?,'own')", (kid, s))
        x("DELETE FROM jobs WHERE keyword_id=? AND kind='mention' AND sub=? AND status!='done'", (kid, s))
    worker.enqueue_keyword(kid)
    return {"ok": True}


class BoostIn(BaseModel):
    sub: str
    posts_only: bool = False   # 댓글 작업은 그대로(댓글은 느려서 앞당기면 줄이 막힘)
    kid: int = 0               # unboost: 이 키워드만


class KidsIn(BaseModel):
    kids: list[int]


@app.post("/api/yt_redo")
def yt_redo(months: int = 13):
    """모든 키워드의 최근 N개월 유튜브를 예전과 같은 깊이로 다시 받음(보름씩 나눠 받는 방식 적용)."""
    ms = worker.all_months()[-months:]
    n = 0
    for r in q("SELECT keyword_id, start, end, capped FROM yt_windows WHERE status!='split'"):
        if r["start"][:7] in ms:
            gp = {1: "sample", 2: "deep", 3: "sample", 4: "sample"}.get(r["capped"])
            worker._add(r["keyword_id"], "yt", 6, month=r["start"][:7], start=r["start"], end=r["end"], **({"gprop": gp} if gp else {}))
            n += 1
    return {"ok": True, "jobs": n}


@app.post("/api/yt_equalize")
def yt_equalize_all():
    """모든 키워드: 달마다 받은 깊이를 맞춤(들쭉날쭉한 월별 영상 수 고치기)."""
    return {"ok": True, "jobs": sum(worker.yt_equalize(r["id"]) for r in q("SELECT id FROM keywords"))}


@app.post("/api/yt_drop_old")
def yt_drop_old():
    """지난 달 이전 달의 대기 중인 유튜브 다시 받기 취소(오래된 달은 유튜브가 영상을 숨겨 다시 받아도 의미 없음)."""
    keep = "9999"   # 업로드 수는 하루 단위(ytday)로 바뀜 → 달 단위 깊게·표본 받기는 전부 취소
    n = q("SELECT COUNT(*) n FROM jobs WHERE kind='yt' AND status IN ('queued','hold') AND month < ? AND gprop IN ('deep','deep2','sample')", (keep,))[0]["n"]
    x("DELETE FROM jobs WHERE kind='yt' AND status IN ('queued','hold') AND month < ? AND gprop IN ('deep','deep2','sample')", (keep,))
    return {"ok": True, "dropped": n}


class FilmotIn(BaseModel):
    kid: int
    data: dict   # {"2025-01": [n, est]}


FILMOT_Q = {105: [["citizen", "watch"]], 189: [["inbody"]], 183: [["seiko", "presage"]]}   # Filmot에 넣은 검색어가 표기와 다른 키워드(단어 모두 포함)


def title_months(kid, daily, filmot):
    """Filmot(10월까지) 뒤를 이음: 날마다 센 영상(ytday) 중 제목에 검색어가 든 것만 달별로 셈 = Filmot과 같은 기준(제목).
    센 날만 쓰고, 아직 다 못 센 달은 하루 평균 × 그 달 날수로 늘림(est=1)."""
    import calendar, re
    if not filmot or not daily:
        return {}
    last = max(filmot)
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=?", (kid,))]
    pats = FILMOT_Q.get(kid) or [[t] for t in terms]
    nz = lambda t: " " + " ".join(re.sub(r"[^0-9a-z가-힣ぁ-ヿ一-鿿]+", " ", (t or "").lower()).split()) + " "   # 점·따옴표 등은 띄어쓰기로(dr.althea = dr althea)
    rx = [[nz(w) for w in g] for g in pats]
    days = {d for d in daily if d[:7] > last}
    if not days:
        return {}
    cnt = {}
    for r in q("SELECT substr(published,1,10) d, title FROM yt_videos WHERE keyword_id=? AND published>=?", (kid, min(days))):
        if r["d"] in days and (tt := nz(r["title"])) and any(all(w in tt for w in g) for g in rx):
            cnt[r["d"][:7]] = cnt.get(r["d"][:7], 0) + 1
    out = {}
    for m in sorted({d[:7] for d in days}):
        nd = calendar.monthrange(int(m[:4]), int(m[5:]))[1]
        have = sum(1 for d in days if d[:7] == m)
        if have < 7:
            continue
        n = cnt.get(m, 0)
        v = n if have >= nd else n / have * nd
        out[m] = [round(v), int(have < nd), have, None]   # 보정 비율은 안 곱함: 지난 날을 뒤늦게 세면 유튜브가 옛 영상을 숨겨 비율이 2~50배로 부풀었음(12/06 실측)
    return out



@app.post("/api/ytday_calib")
def ytday_calib(body: KidsIn, start: str = "2026-10-06", n: int = 7, force: int = 0):
    """Filmot 이음 보정용: 그 키워드들의 10월 하루치(기본 10/6~12)를 직접 셈 → 같은 날들의 Filmot 값과 비율을 잡음."""
    d0 = dt.date.fromisoformat(start); k = 0
    for kid in body.kids:
        for i in range(n):
            d = (d0 + dt.timedelta(i)).isoformat()
            if force or not q("SELECT 1 FROM yt_daily WHERE keyword_id=? AND day=?", (kid, d)):   # force: 다시 셈(표기 맞추기를 고친 뒤)
                worker._add(kid, "ytday", 7, start=d, month=d[:7]); k += 1
    return {"ok": True, "jobs": k}


@app.post("/api/yt_filmot")
def yt_filmot(body: FilmotIn):
    """Filmot에서 센 과거 월별 업로드 수 넣기(유튜브 검색은 오래된 영상을 숨겨 과거 달을 못 셈)."""
    for m, (n, est) in body.data.items():
        x("INSERT OR REPLACE INTO yt_filmot VALUES(?,?,?,?,?)", (body.kid, m, int(n), int(est), worker.now_iso()))
    return {"ok": True, "n": len(body.data)}


@app.post("/api/yt_now")
def yt_now(kid: int):
    """그 키워드의 대기 중인 유튜브 작업을 맨 앞으로."""
    x("UPDATE jobs SET priority=-5 WHERE keyword_id=? AND kind IN ('yt','ytday') AND status='queued'", (kid,))
    return {"ok": True, "jobs": q("SELECT COUNT(*) n FROM jobs WHERE keyword_id=? AND kind IN ('yt','ytday') AND status='queued'", (kid,))[0]["n"]}


@app.post("/api/yt_old_redo")
def yt_old_redo(before: str = "2026-12-02T12:40:00"):
    """보름씩 나눠 받기 전(한 달 통째 검색)에 받은 달은 유튜브가 결과를 들쭉날쭉 끊어 3~4달마다 2배로 튐(카시오 210↔460)
    → 그 달들을 '얕게 받음'(2)으로 표시하고 8페이지·보름씩으로 다시 받음(최근 달 맞추기보다 뒤)."""
    n = 0
    for r in q("SELECT keyword_id, start, end FROM yt_windows WHERE status!='split' AND capped=0 AND updated_at < ?", (before,)):
        x("UPDATE yt_windows SET capped=2 WHERE keyword_id=? AND start=?", (r["keyword_id"], r["start"]))
        worker._add(r["keyword_id"], "yt", 7, month=r["start"][:7], start=r["start"], end=r["end"], gprop="deep")
        n += 1
    return {"ok": True, "jobs": n}


@app.post("/api/yt_deep")
def yt_deep(body: KidsIn):
    """기세 상위 키워드: 유튜브 검색 한도에 걸린 달을 25페이지까지 다시 받음(8페이지 작업은 취소)."""
    n = 0
    for kid in body.kids:
        x("DELETE FROM jobs WHERE keyword_id=? AND kind='yt' AND gprop='deep' AND status IN ('queued','hold')", (kid,))
        for r in q("SELECT start, end FROM yt_windows WHERE keyword_id=? AND capped IN (1,2)", (kid,)):
            worker._add(kid, "yt", 1, month=r["start"][:7], start=r["start"], end=r["end"], gprop="deep2")
            n += 1
    return {"ok": True, "jobs": n}


@app.post("/api/keywords/{kid}/unboost_comments")
def unboost_comments(kid: int):
    """댓글 검색은 한 번에 수십 초 걸려 맨 앞에 두면 레딧 전체가 멈춤 → 글 뒤로."""
    x("UPDATE jobs SET priority=5 WHERE keyword_id=? AND kind='mention' AND term LIKE 'c:%' AND status IN ('queued','hold')", (kid,))
    return {"ok": True}


@app.post("/api/keywords/{kid}/boost_comments")
def boost_comments(kid: int):
    """그 키워드의 레딧 댓글 언급 작업을 맨 앞으로."""
    x("UPDATE jobs SET priority=-20, tries=0, next_at=0 WHERE keyword_id=? AND kind='mention' AND term LIKE 'c:%' AND status IN ('queued','hold')", (kid,))
    return {"ok": True}


@app.post("/api/trends_reorder")
def trends_reorder():
    """밀린 구글 작업 정리: 전세계 주간 먼저, 월별(5년)은 30일 안에 받은 건 취소."""
    x("UPDATE jobs SET priority=CASE WHEN month='W' AND geo='WW' AND gprop='web' THEN 0 WHEN month='W' AND geo='WW' THEN 1 "
      "WHEN month='W' AND gprop='froogle' THEN 4 WHEN month='W' THEN 3 ELSE 6 END, tries=0 WHERE kind='trends' AND status IN ('queued','hold') AND priority>-20")
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).isoformat(timespec="seconds")
    n = x("DELETE FROM jobs WHERE kind='trends' AND status IN ('queued','hold') AND IFNULL(month,'')!='W' AND EXISTS "
          "(SELECT 1 FROM trends t WHERE t.batch=jobs.keyword_id||':'||jobs.gprop||':'||jobs.geo AND t.updated_at>?)", (cut,)).rowcount
    left = {r["k"]: r["n"] for r in q("SELECT IFNULL(month,'M')||' '||gprop||' '||geo k, COUNT(*) n FROM jobs WHERE kind='trends' AND status IN ('queued','hold') GROUP BY 1")}
    return {"ok": True, "deleted": n, "left": left}


@app.post("/api/keywords/{kid}/trends_now")
def trends_now(kid: int):
    """그 키워드의 전세계 주간 구글·유튜브 검색을 바로 다시 받음(맨 앞)."""
    for g in ("web", "youtube"):
        x("DELETE FROM jobs WHERE kind='trends' AND keyword_id=? AND gprop=? AND geo='WW' AND month='W' AND status IN ('queued','hold')", (kid, g))
        worker._add(kid, "trends", -20, gprop=g, geo="WW", month="W")
    return {"ok": True}


@app.post("/api/amz_retry")
def amz_retry(all: int = 0):
    """아마존 검색량이 없던 키워드를 다시 시도(all=1이면 전부 다시 — 검색어별 값 채우기 등)."""
    ids = [r["key"].split(":")[1] for r in q("SELECT key FROM meta WHERE key LIKE 'amz_none:%'")]
    if all:
        ids = [str(r["id"]) for r in q("SELECT id FROM keywords")]
    x("DELETE FROM meta WHERE key LIKE 'amz_none:%'")
    for kid in ids:
        worker._add(int(kid), "amz", 1, gprop="amazon", geo="US", month="M")
    return {"ok": True, "jobs": len(ids)}


@app.post("/api/unboost_scans")
def unboost_scans():
    x("UPDATE jobs SET priority=2 WHERE kind='scan' AND priority<0 AND status IN ('queued','hold')")
    return {"ok": True}


@app.post("/api/keywords/{kid}/boost_scans")
def boost_scans(kid: int):
    """그 키워드가 보는 커뮤니티의 '통째로 받기' 작업을 맨 앞으로(최근 달부터)."""
    n = 0
    d = build(kid)
    months = [m for m in d["months"] if m >= C.MENTION_POST_START]   # 이번 달도(빠지면 차트 끝이 비어 보임)
    for s in q("SELECT name FROM subreddits WHERE keyword_id=? AND kind='mention'", (kid,)):
        have = (d.get("mentions") or {}).get(s["name"], {})
        if worker._bulk(s["name"]) and any(m not in have for m in months):   # 이 키워드에 빈 달이 있는 곳만
            worker.enqueue_scans(s["name"], kid, -20)
            n += x("UPDATE jobs SET priority=-20, tries=0, next_at=0 WHERE kind='scan' AND lower(sub)=lower(?) "
                   "AND status IN ('queued','hold')", (s["name"],)).rowcount
    return {"ok": True, "jobs": n}


@app.post("/api/unboost_sub")
def unboost_sub(body: BoostIn):
    """맨 앞에 세운 무거운 커뮤니티 작업을 보통 순서로 되돌림(줄을 막을 때)."""
    sub = _clean_sub(body.sub)
    x("UPDATE jobs SET priority=3 WHERE kind='mention' AND lower(sub)=lower(?) AND priority<0 AND status IN ('queued','hold')"
      + (" AND keyword_id=?" if body.kid else ""), (sub, body.kid) if body.kid else (sub,))
    return {"ok": True}


@app.post("/api/keywords/{kid}/boost_sub")
def boost_sub(kid: int, body: BoostIn):
    """한 커뮤니티의 빈 달을 달 단위 작업으로 맨 앞에 세움(급히 채울 때)."""
    sub = _clean_sub(body.sub)
    d = build(kid)
    have = (d.get("mentions") or {}).get(sub, {})
    months = [m for m in d["months"] if m >= C.MENTION_POST_START and m not in have]
    x("UPDATE jobs SET priority=-20, tries=0, next_at=0 WHERE keyword_id=? AND kind='mention' AND sub=? AND status IN ('queued','hold')"
      + (" AND term NOT LIKE 'c:%'" if body.posts_only else ""), (kid, sub))
    n = 0
    for t in worker.reddit_terms(kid):
        for m in months:
            a, b = worker.month_bounds(m)
            worker._add(kid, "mention", -20, sub=sub, term=t, month=m, start=a, end=b)
            n += 1
    return {"ok": True, "months": months, "jobs": n}


@app.post("/api/keywords/{kid}/reddit_terms")
def set_reddit_terms(kid: int, body: SubsIn):
    """레딧 언급 검색에만 쓰는 추가 검색어(예: rhode)."""
    terms = [t.strip().lower() for t in body.subs if t.strip()]
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"rterms:{kid}", json.dumps(terms), time.time()))
    worker.enqueue_keyword(kid)
    return {"ok": True, "terms": worker.reddit_terms(kid)}


@app.post("/api/keywords/{kid}/probe")
def probe_subs(kid: int, body: SubsIn):
    """후보 서브레딧을 넣으면, 키워드 언급 수를 세어 많은 곳만 자동으로 추적한다."""
    have = {r["name"].lower() for r in q("SELECT name FROM subreddits WHERE keyword_id=?", (kid,))}
    for s in filter(None, map(_clean_sub, body.subs)):
        if s.lower() not in have:
            x("INSERT OR REPLACE INTO candidates(keyword_id,name,score,hits) VALUES(?,?,0,NULL)", (kid, s))
    x("DELETE FROM meta WHERE key=?", (f"disc_{kid}",))
    worker._add(kid, "discover", 0)
    return {"ok": True}


@app.delete("/api/keywords/{kid}/subs/{sub}")
def remove_sub(kid: int, sub: str):
    x("DELETE FROM subreddits WHERE keyword_id=? AND name=?", (kid, sub))
    x("DELETE FROM jobs WHERE keyword_id=? AND sub=? AND status!='done'", (kid, sub))
    return {"ok": True}


@app.delete("/api/keywords/{kid}")
def delete_keyword(kid: int):
    for t in ("variants", "subreddits", "candidates", "jobs", "global_counts", "global_months",
              "yt_videos", "yt_windows", "yt_snapshots", "tt_snapshots", "tt_history"):
        x(f"DELETE FROM {t} WHERE keyword_id=?", (kid,))
    x("DELETE FROM trends WHERE batch LIKE ?", (f"{kid}:%",))
    x("DELETE FROM trends_term WHERE batch LIKE ?", (f"{kid}:%",))
    for t in ("gbasis", "topic_bad", "trends_w_term"):
        x(f"DELETE FROM {t} WHERE keyword_id=?", (kid,))
    x("DELETE FROM keywords WHERE id=?", (kid,))
    return {"ok": True}


@app.post("/api/keywords/{kid}/merge_into/{dst}")
def merge_into(kid: int, dst: int):
    """키워드 합치기: kid에만 있는 틱톡 기록을 dst로 옮기고 kid는 지움(표기는 dst의 변형으로 이미 들어가 있어야 함)."""
    if not q("SELECT 1 FROM keywords WHERE id=?", (dst,)) or kid == dst:
        raise HTTPException(400, "대상 키워드 없음")
    x("INSERT OR IGNORE INTO tt_history SELECT ?, week, value FROM tt_history WHERE keyword_id=?", (dst, kid))
    x("INSERT OR IGNORE INTO tt_snapshots SELECT ?, tag, day, videos, views FROM tt_snapshots WHERE keyword_id=?", (dst, kid))
    for m in ("ttsrc", "ttvid", "soc"):
        x("INSERT OR IGNORE INTO meta SELECT ?, value, updated_at FROM meta WHERE key=?", (f"{m}:{dst}", f"{m}:{kid}"))
    for t in ("trends_w", "yt_daily", "yt_filmot", "high_log", "krank"):
        x(f"DELETE FROM {t} WHERE keyword_id=?", (kid,))
    return delete_keyword(kid)


@app.post("/api/keywords/{kid}/full")
def full_history(kid: int):
    """이 키워드만 유튜브·레딧 댓글 언급을 2019년부터 다 받기(우선순위는 뒤로)."""
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"full:{kid}", "1", time.time()))
    worker.enqueue_keyword(kid)
    x("UPDATE jobs SET priority=MAX(priority,6) WHERE keyword_id=? AND status='queued' AND "
      "((kind='yt' AND start<?) OR (kind='mention' AND term LIKE 'c:%' AND start<?))",
      (kid, C.YT_WEB_START + "-01", worker.all_months()[-C.COMMENT_MONTHS] + "-01"))
    return {"ok": True}


@app.post("/api/keywords/{kid}/yt_reset")
def yt_reset(kid: int):
    """유튜브를 처음부터 다시 받음(검색 방식이 바뀌었을 때)."""
    x("DELETE FROM yt_windows WHERE keyword_id=?", (kid,))
    x("DELETE FROM jobs WHERE keyword_id=? AND kind='yt' AND status!='done'", (kid,))
    worker.enqueue_keyword(kid)
    return {"ok": True}


@app.post("/api/keywords/{kid}/refresh")
def refresh(kid: int):
    worker.enqueue_keyword(kid, refresh=True)
    return {"ok": True}


BEAUTY = "https://cbturbomax.github.io"   # 뷰티사무라이 '업계 트렌드' 칸이 화면에서 바로 읽어 감(12/23 CB 허락: 실리콘투 화물 하나만, 읽기만)


@app.get("/api/other/{name}")
def other_get(name: str, res: Response):
    if name not in other.DATA:
        raise HTTPException(404, "없는 지표")
    if name == "ship_silicon2":
        res.headers["Access-Control-Allow-Origin"] = BEAUTY
        res.headers["Vary"] = "Origin"
    return other.DATA[name]()


@app.get("/api/other/amazon_blokees/raw")
def amazon_raw(name: str = "keepa", asin: str = ""):
    """아마존 블로키: Apify 에서 받은 원자료 확인용(점검)."""
    from . import amazon
    return amazon.raw(name if name in ("keepa", "discover") else "keepa", asin)


@app.post("/api/other/{name}/refresh")
def other_refresh(name: str):
    if name not in other.REFRESH:
        raise HTTPException(404, "없는 지표")
    if name.startswith("walmart_") or name.startswith("amazon_"):   # 오래 걸림(처음엔 리뷰 전체 기간) → 뒤에서 돌리고 바로 답함
        import threading
        threading.Thread(target=other.REFRESH[name], daemon=True).start()
        return {"ok": True, "started": True}
    return other.REFRESH[name]()


def _metrics(kid):
    """키워드끼리 바로 비교되는 절대값(최근 12개월): 유튜브 조회수 합·영상 수, 레딧 글 수."""
    since_d = worker.today().replace(day=1) - dt.timedelta(days=365)
    since, since_m = since_d.isoformat(), since_d.isoformat()[:7]
    y = q("SELECT SUM(views) v, COUNT(*) n FROM yt_videos WHERE keyword_id=? AND published>=?", (kid, since))[0]
    subs = q("SELECT name,kind FROM subreddits WHERE keyword_id=?", (kid,))
    own = [s["name"] for s in subs if s["kind"] == "own"]
    men = [s["name"] for s in subs if s["kind"] == "mention"]
    ph = lambda v: ",".join("?" * len(v))
    rp, has_r = 0, False   # 아직 받은 데이터가 없는 지표는 '없음'(0점이 아니라 점수 계산에서 뺌)
    if own:
        rp += q(f"SELECT IFNULL(SUM(posts),0) v FROM sub_monthly WHERE month>=? AND sub IN ({ph(own)})", (since_m, *own))[0]["v"]
        has_r = bool(q(f"SELECT 1 FROM sub_monthly WHERE sub IN ({ph(own)}) LIMIT 1", own))
    terms = worker.reddit_terms(kid)
    if men and terms:
        r = q(f"SELECT IFNULL(SUM(count),0) v, COUNT(*) n FROM mention_windows WHERE start>=? AND status!='split' "
              f"AND sub IN ({ph(men)}) AND term IN ({ph(terms)})", (since, *men, *terms))[0]
        rp += r["v"]
        has_r = has_r or r["n"] > 0
    return {"yt_views": (y["v"] or 0) if y["n"] else None, "yt_videos": y["n"] or None, "reddit_posts": rp if has_r else None}


def _info(d):
    """목록·신고가 표·텔레그램에 쓰는 값. 화면 자료를 계산할 때 한 번만 뽑아 저장(cache.py)."""
    return {"id": d["id"], "keyword": d["keyword"], "category": d["category"], "other": d["other"], "cur_month": d["cur_month"],
            "m": _metrics(d["id"]), "mom": momentum(d), "mfull": _mention_full(d),
            "alerts": [{k: v for k, v in a.items() if k != "series"} for a in base_alerts(d)]}   # 차트용 값은 텔레그램 보낼 때만 다시 계산


def _lite(d):
    """다른 키워드 차트에 겹쳐 그릴 때 필요한 것만(screen 의 rawPts 가 읽는 칸). 레딧은 커뮤니티 합계로."""
    own, men, menc = {}, {}, {}
    for ms in d["own"].values():
        for m, v in ms.items():
            a = own.setdefault(m, [0, 0])
            a[0] += v[0]; a[1] += v[1]
    for src, dst in ((d["mentions"], men), (d["mentions_c"], menc)):
        for ms in src.values():
            for m, by in ms.items():
                dst[m] = {"_": dst.get(m, {}).get("_", 0) + sum(by.values())}
    return {**{k: d[k] for k in ("id", "keyword", "category", "country", "months", "cur_month", "days_elapsed", "today", "ja", "zh",
                                 "trends_w", "tiktok_history", "tiktok_src")},
            "lite": 1, "own": {"_": own} if own else {}, "mentions": {"_": men} if men else {}, "mentions_c": {"_": menc} if menc else {},
            "youtube": {k: d["youtube"][k] for k in ("daily", "filmot", "title_m")}}


@app.get("/api/keywords")
def keywords_get(request: Request):
    return _hot(request, "keywords")


def keywords():
    """목록 + 인기 점수. 키워드끼리 바로 비교되는 절대값만 씀(최근 12개월):
    유튜브 영상 조회수 합, 유튜브 영상 수, 레딧 글 수(전용 커뮤니티 전체 + 다른 커뮤니티 언급).
    지표마다 키워드 사이 백분위(0~100)를 매기고 평균 → 인기 점수. 구글·틱톡은 키워드마다 따로 정규화된 값이라 제외."""
    ks = [dict(r) for r in q("SELECT id,name,category,country FROM keywords")]
    inf = cache.infos()   # 키워드마다 계산해 둔 값(_info). 아직 없는 키워드는 '수집 중'
    for k in ks:
        k["m"] = dict((inf.get(k["id"]) or {}).get("m") or {"yt_views": None, "yt_videos": None, "reddit_posts": None})
    for key in ("yt_views", "yt_videos", "reddit_posts"):
        vals = sorted(k["m"][key] for k in ks if k["m"][key] is not None)
        for k in ks:   # 백분위: 데이터가 있는 키워드 중 나보다 작은 비율
            x = k["m"][key]
            k["m"][key + "_pct"] = None if x is None else round(100 * sum(1 for y in vals if y < x) / max(1, len(vals) - 1))
    for k in ks:
        ps = [k["m"][key + "_pct"] for key in ("yt_views", "yt_videos", "reddit_posts") if k["m"][key + "_pct"] is not None]
        k["score"] = round(sum(ps) / len(ps)) if ps else 0
        k["n_metrics"] = len(ps)
    f = C.ROOT / "seed" / "importance.txt"
    order = [l.strip().lower() for l in f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")] if f.exists() else []
    rank = {n: i for i, n in enumerate(order)}
    for k in ks:
        k["rank"] = rank.get(k["name"], 10 ** 6)
    for k in ks:
        k.update((inf.get(k["id"]) or {}).get("mom") or {"mom": None, "near": None, "yoy": None})
    return sorted(ks, key=lambda r: (-(r["mom"] if r["mom"] is not None else -1), -r["score"], r["name"]))


class GroupIn(BaseModel):
    category: str = ""
    country: str = ""


@app.post("/api/keywords/{kid}/group")
def set_group(kid: int, body: GroupIn):
    x("UPDATE keywords SET category=?, country=? WHERE id=?",
      (body.category.strip() or None, body.country.strip() or None, kid))
    return {"ok": True}


# ── 유튜브 API 키 등록 ─────────────────────────────────────
class KeyIn(BaseModel):
    key: str


class TTHistIn(BaseModel):
    keyword: str
    rows: list[list]   # [[week 'YYYY-MM-DD', value], ...]
    unit: str = "activity"   # activity(키워드 활동 지수) | views(회사 단위 해시태그 조회수)
    label: str = ""           # views일 때 회사명·종목코드
    videos: list[list] = []   # exolyt: [[month 'YYYY-MM-01', 신규 영상 수], ...]


@app.post("/api/tiktok/history")
def tiktok_history(body: TTHistIn):
    r = q("SELECT id FROM keywords WHERE name=?", (body.keyword.strip().lower(),))
    if not r:
        raise HTTPException(404, "키워드 없음")
    kid = r[0]["id"]
    x("DELETE FROM tt_history WHERE keyword_id=?", (kid,))
    for wk, v in body.rows:
        x("INSERT OR REPLACE INTO tt_history VALUES(?,?,?)", (kid, wk, float(v)))
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"ttsrc:{kid}", json.dumps({"unit": body.unit, "label": body.label}), time.time()))
    if body.videos:
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"ttvid:{kid}", json.dumps(body.videos), time.time()))
    return {"ok": True, "n": len(body.rows)}


class TrendsIn(BaseModel):
    keyword: str
    gprop: str = "web"        # web | youtube
    geo: str = "US"           # US | WW
    rows: list[list]          # [[week 'YYYY-MM-DD', value], ...] (주간 0~100)


@app.post("/api/trends/import")
def trends_import(body: TrendsIn):
    """다른 경로(TickerTrends 경유 구글 트렌드 5년 주간)로 받은 값을 월평균으로 넣음. 이미 받은 구글 원자료가 있으면 건드리지 않음."""
    r = q("SELECT id FROM keywords WHERE name=?", (body.keyword.strip().lower(),))
    if not r:
        raise HTTPException(404, "키워드 없음")
    kid = r[0]["id"]
    batch = f"{kid}:{body.gprop}:{body.geo}"
    if q("SELECT 1 FROM trends WHERE batch=? AND adjusted=0 LIMIT 1", (batch,)):
        return {"ok": True, "skipped": "이미 있음"}
    term = (q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid LIMIT 1", (kid,)) or [{"term": body.keyword}])[0]["term"]
    mon = {}
    for wk, v in body.rows:
        mon.setdefault(str(wk)[:7], []).append(float(v))
    avg = {m: sum(v) / len(v) for m, v in mon.items()}
    top = max(avg.values() or [0]) or 1
    cur = worker.today().isoformat()[:7]
    x("BEGIN")
    x("DELETE FROM trends WHERE batch=?", (batch,))
    for m, v in sorted(avg.items()):
        x("INSERT OR REPLACE INTO trends VALUES(?,?,?,?,?,?,?,1,?)",
          (batch, term, body.gprop, body.geo, m, round(v / top * 100, 1), int(m == cur), worker.now_iso()))
    x("UPDATE jobs SET status='done', msg='TickerTrends 경유로 채움' WHERE keyword_id=? AND kind='trends' AND gprop=? AND geo=? AND status!='done'",
      (kid, body.gprop, body.geo))
    x("COMMIT")
    return {"ok": True, "months": len(avg)}


class JaIn(BaseModel):
    term: str   # 일본어 검색어(예: くら寿司)
    ko: str     # 한글 뜻·읽기(예: 쿠라 스시)


class ZhIn(BaseModel):
    term: str   # 중국어 검색어(예: 布鲁可)
    ko: str     # 한글 읽기(예: 부루커)


@app.post("/api/keywords/{kid}/zh")
def set_zh(kid: int, body: ZhIn):
    """중국 검색(더우인 지수)용 중국어 검색어와 그 한글 읽기. 바꾸면 그 키워드의 더우인 값을 지움."""
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"zh:{kid}", json.dumps({"term": body.term, "ko": body.ko}, ensure_ascii=False), time.time()))
    x("DELETE FROM trends_w WHERE keyword_id=? AND gprop='douyin'", (kid,))
    return {"ok": True}


@app.get("/api/dy/probe")
def dy_probe(url: str, wait: int = 12, mobile: int = 0, keep: str = ""):
    """진단: 더우인 공개 페이지를 브라우저로 열어 받는 JSON·화면 글자를 봄(로그인 없음)."""
    from .sources import douyin as d
    return d.probe(url, min(wait, 40), bool(mobile), keep)


@app.get("/api/dy/get")
def dy_get(url: str, mobile: int = 0, find: str = ""):
    from .sources import douyin as d
    return d.get(url, bool(mobile), find)


@app.get("/api/dy/shot")
def dy_shot():
    from fastapi.responses import FileResponse
    return FileResponse("/data/douyin_probe.png")


@app.get("/api/dy/ti")
def dy_ti(kw: str = "布鲁可", start: str = "", end: str = "", app_name: str = "aweme"):
    """巨量算数 검색지수 시험: 쿠키(DOUYIN_COOKIE) 유무, 응답 상태, 받은 기간 앞뒤만 보여 줌(쿠키 값은 안 보임)."""
    import datetime as _dt
    from .sources import douyin
    e = end or (_dt.date.today() - _dt.timedelta(days=1)).strftime("%Y%m%d")
    s = start or (_dt.date.today() - _dt.timedelta(days=180)).strftime("%Y%m%d")
    r = douyin.hot_trend([[k for k in kw.split(",") if k][:5]], s, e, app=app_name)
    for it in r.get("results", []):
        d = it.pop("data", None)
        if isinstance(d, dict):
            it["keys"] = list(d.keys())[:10]
            hl = d.get("hot_list") or []
            it["series"] = []
            for h in hl:
                pts = h.get("search_hot_list") or []
                it["series"].append({"kw": h.get("keyword"), "n": len(pts), "first": pts[:2], "last": pts[-2:],
                                     "keys": list(h.keys())[:12]})
    r["cookie"] = douyin.has_cookie()
    return r


@app.get("/api/dy/jsgrep")
def dy_jsgrep(url: str, pat: str, ctx: int = 150, limit: int = 40):
    from .sources import douyin
    return douyin.jsgrep(url, pat, ctx, limit)


@app.get("/api/dy/idx/state")
def dyidx_state():
    from . import douyin_index
    return douyin_index.state()


@app.get("/api/dy/idx/discover")
def dyidx_discover(kw: str = "布鲁可", wait: int = 10):
    from . import douyin_index
    return douyin_index.discover(kw, wait)


@app.get("/api/dy/idx/shot")
def dyidx_shot():
    from fastapi.responses import FileResponse
    return FileResponse("/data/dyidx_probe.png")


@app.get("/api/dy/idx/dump")
def dyidx_dump(find: str = "", n: int = 8000):
    """저장해 둔 응답 중 find 가 들어간 것만(쿠키·개인정보는 응답 본문에 없음)."""
    import json as _j
    d = _j.load(open("/data/dyidx_probe.json"))
    hits = [r for r in d.get("resp", []) if find in (r.get("url", "") + r.get("body", ""))]
    return {"n": len(hits), "items": [{"url": r.get("url"), "q": r.get("q"), "body": (r.get("body") or "")[:n]} for r in hits[:10]],
            "parsed": [c[:n] for c in d.get("parsed", []) if find in c][:5]}


@app.get("/api/dy/vtags")
def dy_vtags(vids: str):
    """영상 번호들(쉼표) → 붙은 화제 이름·번호."""
    from .sources import douyin as d
    out = {}
    for v in vids.split(",")[:30]:
        try:
            out[v] = d.video_tags(v.strip())
        except Exception as e:
            out[v] = f"{type(e).__name__}: {str(e)[:80]}"
        time.sleep(1)
    return out


@app.get("/api/dy/settag")
def dy_settag(name: str, cid: str):
    """키워드에 더우인 화제 번호를 정함(화제 이름은 더우인에서 확인해 넣음)."""
    from .sources import douyin as d
    from . import douyin_tags as dt_
    r = q("SELECT id FROM keywords WHERE lower(name)=?", (name.lower(),))
    if not r:
        return {"error": "키워드 없음"}
    info = d.tag_info(cid)
    if not info:
        return {"error": "화제 없음"}
    dt_.set_tag(r[0]["id"], cid, info["name"])
    return {"ok": True, **info}


@app.get("/api/dy/snap")
def dy_snap(force: int = 0):
    from . import douyin_tags as dt_
    dt_.load_seed()
    return dt_.snap_all(bool(force))


@app.get("/api/dx/account")
def dx_account():
    """DataXAPI 잔액(무료 호출)."""
    from . import dataxapi as dx
    if not dx.key():
        return {"error": "DATAXAPI_KEY 없음"}
    return dx.account()


@app.get("/api/dx/catalog")
def dx_catalog(kind: str = "xhs"):
    from . import dataxapi as dx
    return dx.catalog(kind)


@app.get("/api/dx/fetch")
def dx_fetch(kind: str, word: str, since: str = "", until: str = ""):
    """돈이 드는 호출 — 응답은 파일로 남김. 같은 조건으로 이미 받은 게 있으면 다시 사지 않고 그걸 보여 줌. kind=dy(더우인)|xhs(샤오홍슈)"""
    from . import dataxapi as dx
    if kind not in dx.PATHS:
        raise HTTPException(400, "kind")
    if not dx.key():
        return {"error": "DATAXAPI_KEY 없음"}
    for n in reversed(dx.saved()):
        d = dx.load(n)
        if n.startswith(kind + "_") and d.get("http") == 200 and (d.get("req") or {}).get("keywords") == [word] \
           and (kind == "xhs" or ((d.get("req") or {}).get("since", "")[:10] == since and (d.get("req") or {}).get("until", "")[:10] == until)):
            return {"file": n, "reused": True, "meta": (d.get("resp") or {}).get("meta"), "summary": dx.summary(d.get("resp"))}
    name, code, j = dx.history(kind, word, since, until)
    meta = (j or {}).get("meta") if isinstance(j, dict) else None
    return {"file": name, "http": code, "code": (j or {}).get("code") if isinstance(j, dict) else None,
            "error": (j or {}).get("error") if isinstance(j, dict) else None, "warnings": (j or {}).get("warnings") if isinstance(j, dict) else None,
            "billing": (meta or {}).get("billing"), "summary": dx.summary(j)}


@app.get("/api/dx/saved")
def dx_saved(name: str = ""):
    from . import dataxapi as dx
    if not name:
        return dx.saved()
    d = dx.load(name)
    return {"req": d.get("req"), "http": d.get("http"), "meta": (d.get("resp") or {}).get("meta"), "summary": dx.summary(d.get("resp"))}


@app.post("/api/keywords/{kid}/ja")
def set_ja(kid: int, body: JaIn):
    """일본 브랜드: 일본어 검색어와 그 한글 뜻(화면에 괄호로 보여 줌)."""
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (f"ja:{kid}", json.dumps({"term": body.term, "ko": body.ko}, ensure_ascii=False), time.time()))
    return {"ok": True}


@app.post("/api/trends/weekly")
def trends_weekly_import(body: TrendsIn):
    """다른 경로(TickerTrends 경유 구글 트렌드 5년 주간)로 받은 주간 값을 그대로 넣음."""
    r = q("SELECT id FROM keywords WHERE name=?", (body.keyword.strip().lower(),))
    if not r:
        raise HTTPException(404, "키워드 없음")
    kid = r[0]["id"]
    x("BEGIN")
    x("DELETE FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=?", (kid, body.gprop, body.geo))
    for wk, v in body.rows:
        x("INSERT OR REPLACE INTO trends_w VALUES(?,?,?,?,?,?,?)", (kid, body.gprop, body.geo, str(wk)[:10], float(v), 0, worker.now_iso()))
    x("UPDATE jobs SET status='done', msg='TickerTrends 경유로 채움' WHERE keyword_id=? AND kind='trends' AND month='W' AND gprop=? AND geo=? AND status!='done'",
      (kid, body.gprop, body.geo))
    x("COMMIT")
    return {"ok": True, "weeks": len(body.rows)}


@app.post("/api/settings/youtube")
def set_youtube_key(body: KeyIn):
    key = body.key.strip()
    try:
        youtube.check_key(key)
    except youtube.QuotaExceeded:
        pass  # 키는 맞는데 오늘 한도만 다 쓴 경우
    except Exception as e:
        raise HTTPException(400, f"키 확인 실패: {e}")
    x("INSERT OR REPLACE INTO meta VALUES('yt_key',?,?)", (key, time.time()))
    x("UPDATE jobs SET status='queued', next_at=0, msg='' WHERE kind IN ('yt','ytstats') AND status='hold'")
    for k in q("SELECT id FROM keywords"):
        worker.enqueue_keyword(k["id"])
    return {"ok": True}


PROBES = {   # 다른 수집 경로가 서버에서 되는지 한 번씩 확인(고정 주소만)
    "pin_metrics": "https://trends.pinterest.com/metrics/?terms=rhode&country=US&end_date=2026-11-23&days=730&aggregation=2&normalize_against_group=true&predicted_days=0",
    "pin_page": "https://trends.pinterest.com/search/?q=rhode&country=US",
}


@app.get("/api/probe")
def probe():
    import requests as rq
    out = {}
    for k, u in PROBES.items():
        try:
            r = rq.get(u, headers={"User-Agent": "TrendSamurai/1.0 (personal research dashboard)"}, timeout=20)
            out[k] = [r.status_code, r.text[:400], r.headers.get("content-type")]
        except Exception as e:
            out[k] = [0, type(e).__name__]
    return out


@app.get("/api/probe_pin")
def probe_pin(path: str = "metrics/", qs: str = ""):
    """핀터레스트 트렌드 접근 확인용(trends.pinterest.com 고정)."""
    import requests as rq
    u = "https://trends.pinterest.com/" + path.lstrip("/") + ("?" + qs if qs else "")
    try:
        r = rq.get(u, headers={"User-Agent": "Mozilla/5.0 (TrendSamurai personal research)", "Accept": "application/json, text/plain, */*",
                               "Referer": "https://trends.pinterest.com/"}, timeout=25)
        return {"url": u, "code": r.status_code, "ct": r.headers.get("content-type"), "body": r.text[:3000]}
    except Exception as e:
        return {"url": u, "err": type(e).__name__}


# 틱톡 회사 해시태그 값에 다른 브랜드가 크게 섞이는 키워드(회사의 대표 브랜드가 아님)
TT_MIXED = set()   # 모두 그대로 씀(사용자 결정)


@app.get("/api/probe_amz")
def probe_amz(asin: str = "B0DY11WJ3R", host: str = "www.amazon.com"):
    """아마존 상품 페이지의 '지난달 구매' 표시가 서버에서 받아지는지 확인(공개 페이지, 한 번)."""
    import re as _re
    import requests as rq
    if host not in ("www.amazon.com", "www.amazon.co.jp"):
        raise HTTPException(400, "host")
    try:
        r = rq.get(f"https://{host}/dp/{asin}", headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9"}, timeout=25)
        t = r.text
        return {"code": r.status_code, "len": len(t), "captcha": "captcha" in t.lower(),
                "bought": _re.findall(r"([0-9][0-9.,]*[KkMm]?\+?)\s*bought in past month", t)[:3],
                "title": (_re.search(r'id="productTitle"[^>]*>\s*([^<]{0,120})', t) or [None, None])[1]}
    except Exception as e:
        return {"err": type(e).__name__}


@app.get("/api/probe_ttcc")
def probe_ttcc(tag: str = "medicube", period: int = 1095, country: str = "US"):
    """틱톡 크리에이티브 센터 해시태그 추이가 서버에서 받아지는지 확인."""
    from .sources import tiktok as tk
    try:
        return tk.creative_center(tag, period, country)
    except Exception as e:
        return {"err": f"{type(e).__name__}: {e}"[:300]}


@app.get("/api/windows")
def windows(sub: str, term: str):
    """점검용: 한 커뮤니티·검색어의 저장된 창과 남은 작업."""
    return {"windows": [dict(r) for r in q("SELECT start,end,count,status,updated_at FROM mention_windows WHERE lower(sub)=lower(?) AND term=? ORDER BY start", (sub, term))],
            "jobs": [dict(r) for r in q("SELECT start,end,status,tries,priority,msg FROM jobs WHERE kind='mention' AND lower(sub)=lower(?) AND term=? AND status!='done' ORDER BY start", (sub, term))],
            "scans": [dict(r) for r in q("SELECT id,month,status,priority,msg,next_at FROM jobs WHERE kind='scan' AND lower(sub)=lower(?) ORDER BY id DESC LIMIT 6", (sub,))]}


@app.get("/api/debug/trends")
def debug_trends(kid: int):
    """점검용: 구글 트렌드에 보내는 표기 순서와 최근 작업."""
    return {"terms": [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))][:5],
            "jobs": [dict(r) for r in q("SELECT id,gprop,geo,month,status,priority,tries,msg FROM jobs WHERE keyword_id=? AND kind='trends' ORDER BY id DESC LIMIT 12", (kid,))],
            "rows": [dict(r) for r in q("SELECT gprop,geo,MAX(week) w,COUNT(*) n,MAX(updated_at) u FROM trends_w WHERE keyword_id=? GROUP BY gprop,geo", (kid,))],
            "yt": [dict(r) for r in q("SELECT start,status,n,capped,updated_at FROM yt_windows WHERE keyword_id=? ORDER BY start DESC LIMIT 48", (kid,))],
            "ytjobs": [dict(r) for r in q("SELECT id,month,gprop,status,priority,tries,msg FROM jobs WHERE keyword_id=? AND kind='yt' ORDER BY id DESC LIMIT 12", (kid,))]}


@app.get("/api/stacks")
def stacks():
    """점검용: 워커 스레드가 지금 어디서 멈춰 있는지."""
    import sys, threading, traceback
    names = {t.ident: t.name for t in threading.enumerate()}
    return {names.get(i, str(i)): traceback.format_stack(f)[-6:] for i, f in sys._current_frames().items()
            if names.get(i, "").startswith("worker")}


@app.get("/api/diag")
def diag():
    """저장 공간·DB 쓰기 상태(쓰기 오류 원인 찾기용)."""
    import shutil
    out = {}
    try:
        du = shutil.disk_usage(Path(C.DB_PATH).parent)
        out["disk"] = {"total_mb": du.total // 2**20, "used_mb": du.used // 2**20, "free_mb": du.free // 2**20}
    except Exception as e:
        out["disk"] = repr(e)
    for f in (C.DB_PATH, C.DB_PATH + "-wal"):
        try:
            out[Path(f).name] = os.path.getsize(f) // 2**20
        except Exception as e:
            out[Path(f).name] = repr(e)
    try:
        x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", ("diag:write", "ok", time.time()))
        out["write"] = "ok"
    except Exception as e:
        out["write"] = repr(e)
    return out


@app.get("/api/monid")
def monid_status():
    """모니드 무료 몫을 얼마나 썼나, 지금 무료인 도구(조회만 — 몫을 쓰지 않음)."""
    from . import monid
    return monid.status()


@app.get("/api/insta")
def insta_data():
    from . import insta
    return insta.data()


@app.get("/api/insta/series")
def insta_series():
    from . import insta
    return insta.series()


@app.get("/ig")
def insta_page():
    """인스타그램 시안(주소를 아는 사람만 보는 시험 화면)."""
    from . import insta
    return Response(insta.page(), media_type="text/html; charset=utf-8")


@app.get("/api/monid/series")
def monid_series(k: str = ""):
    """유료 시계열 시험에서 이미 받아 둔 값(여기서 새로 사지 않음)."""
    from . import monid_paid
    r = monid_paid.state()
    return {"spent": r["spent"], "out": {n: v for n, v in r["out"].items() if k in n}}


@app.get("/api/gmaps")
def gmaps_table():
    from . import gmaps
    return gmaps.table()


@app.get("/api/monid/charts")
def monid_charts():
    from . import monid_paid
    return monid_paid.charts()


@app.get("/ai")
def ai_page():
    """AI 답변 속 브랜드 언급·팟캐스트 광고 시안(주소를 아는 사람만 보는 시험 화면)."""
    from . import monid_paid
    return Response(monid_paid.page(), media_type="text/html; charset=utf-8")


@app.get("/api/monid/find")
def monid_find(q: str, skip: str = "", n: int = 60, desc: int = 0):
    """모니드 도구 이름·가격 찾기(받아 둔 목록에서만, q=낱말|낱말)."""
    from . import monid
    return monid.find(q, skip, n, desc)


@app.get("/api/social/{kid}")
def social(kid: int):
    """최근 한 달 레딧 인기 글·댓글, 틱톡 인기 영상."""
    from . import monid
    return monid.social(kid)


@app.get("/api/health")
def health():
    return {"sources": autotune.summary(), "log": list(autotune.LOG), "yt_errs": worker.state.get("yt_errs", {}),
            "yt_pause_left": max(0, int(autotune.PAUSE.get("youtube", 0) - time.time()))}


# ── 2) 진행 상황 ─────────────────────────────────────────
@app.get("/api/status")
def status(kid: int | None = None):
    running = list(worker.state.get("running", {}).values())
    mine = [j for j in running if j["keyword_id"] == kid] if kid else running
    cur = (mine or running or [None])[0]
    where, args = ("WHERE keyword_id=?", (kid,)) if kid else ("", ())
    by_kind = [dict(r) for r in q(f"SELECT kind, status, COUNT(*) n FROM jobs {where} GROUP BY kind, status", args)]
    counts = {}
    for r in by_kind:
        counts[r["status"]] = counts.get(r["status"], 0) + r["n"]
    holds = [dict(r) for r in q(
        f"SELECT sub, term, COUNT(*) n, MIN(start) first, MAX(end) last, MAX(msg) msg, MIN(next_at) next_at "
        f"FROM jobs {where + ' AND' if where else 'WHERE'} status IN ('hold','failed') GROUP BY kind, sub, term", args)]
    waiting = [dict(r) for r in q(
        f"SELECT kind, COUNT(*) n, MIN(next_at) next_at, MAX(msg) msg FROM jobs "
        f"{where + ' AND' if where else 'WHERE'} status='queued' AND next_at>? GROUP BY kind", (*args, time.time()))]
    return {
        "waiting": waiting,
        "current": " · ".join(worker.describe(j) for j in (mine or running)) or None,
        "current_kid": cur["keyword_id"] if cur else None,
        "note": worker.state["note"],
        "cooldown": max(0, int(worker.state["cooldown_until"] - time.time())),
        "counts": counts, "holds": holds, "now": time.time(),
        "by_kind": by_kind,
    }


# ── 3) 결과 데이터 ────────────────────────────────────────
def build(kid: int):
    k = q("SELECT * FROM keywords WHERE id=?", (kid,))
    if not k:
        raise HTTPException(404)
    terms = [r["term"] for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,))]
    subs = q("SELECT name,kind FROM subreddits WHERE keyword_id=? ORDER BY rowid", (kid,))
    months = worker.all_months()
    t = worker.today()

    own = {}
    for s in (s["name"] for s in subs if s["kind"] == "own"):
        rows = {r["month"]: r for r in q("SELECT * FROM sub_monthly WHERE sub=?", (s,))}
        first = min(rows) if rows else None
        own[s] = {m: ([rows[m]["posts"], rows[m]["comments"]] if m in rows else [0, 0])
                  for m in months if first and m >= first}  # 생기기 전 달은 '없음'

    def mention_counts(tms):
        """서브레딧 → 달 → 검색어별 건수. 아직 덜 받은 달은 뺌."""
        ph = ",".join("?" * len(tms))
        out = {}
        for s in (s["name"] for s in subs if s["kind"] == "mention"):
            roots, cnt = set(), {}
            rows = q(f"SELECT term,start,end,count,status FROM mention_windows WHERE sub=? AND term IN ({ph})", (s, *tms))
            for r in rows:
                m = r["start"][:7]
                if (r["start"], r["end"]) == worker.month_bounds(m):
                    roots.add((r["term"], m))
                if r["status"] != "split":
                    cnt[(r["term"], m)] = cnt.get((r["term"], m), 0) + (r["count"] or 0)
            cov = worker.covered(rows)
            out[s] = {m: {tm.removeprefix("c:"): cnt.get((tm, m), 0) for tm in tms} for m in months
                      if all((tm, m) in roots and (tm, m) in cov for tm in tms)}   # 달 전체를 다 센 것만(빈 조각이 0으로 보이지 않게). 다시 세는 중에도 지난번 값을 보여 줌(전엔 다시 셀 때마다 사라졌음)
        return out

    rterms = worker.reddit_terms(kid)
    mentions = mention_counts(rterms) if rterms else {}
    mentions_c = mention_counts(["c:" + rterms[0]]) if rterms else {}   # 댓글은 대표 검색어 하나만
    if mentions_c:   # 댓글 검색을 안 하는 커뮤니티는 '수집 중'으로 보이지 않게 뺌
        mentions_c = {sb: v for sb, v in mentions_c.items() if sb.lower() not in C.COMMENT_SKIP_SUBS}

    tr = {}
    for r in q("SELECT * FROM trends WHERE batch>=? AND batch<? ORDER BY month, rowid", (f"{kid}:", f"{kid};")):   # LIKE 는 표 전체를 훑음 → 범위로
        key = (r["gprop"], r["geo"], r["term"])
        tr.setdefault(key, {})[r["month"]] = [r["value"], r["partial"]]
    trends = [{"gprop": g, "geo": geo, "term": k[0]["name"] if term.startswith("/") else term, "points": pts}   # '/' 로 시작하면 구글 주제
              for (g, geo, term), pts in tr.items() if term in terms or term.startswith("/")]

    # 레딧 전체 언급
    own_names = {s["name"].lower() for s in subs if s["kind"] == "own"}
    glob = {"enabled": C.PULLPUSH_ENABLED, "submission": {}, "comment": {}, "coverage": {}, "top_subs": []}
    for r in q("SELECT kind, month, status, total FROM global_months WHERE keyword_id=?", (kid,)):
        glob[r["kind"]][r["month"]] = {"total": r["total"], "own": 0, "partial": int(r["status"] != "done")}
    top = {}
    recent = set(months[-14:])
    for r in q("SELECT kind, month, sub, count FROM global_counts WHERE keyword_id=?", (kid,)):
        cell = glob[r["kind"]].get(r["month"])
        if cell and r["sub"].lower() in own_names:
            cell["own"] += r["count"]
        if r["month"] in recent:
            row = top.setdefault(r["sub"], {"sub": r["sub"], "submission": 0, "comment": 0})
            row[r["kind"]] += r["count"]
    glob["top_subs"] = sorted(top.values(), key=lambda v: -(v["submission"] + v["comment"]))[:20]
    for kind in ("submission", "comment"):
        c = q("SELECT value FROM meta WHERE key=?", (f"pp_cov_{kind}",))
        if c:
            glob["coverage"][kind] = datetime.fromtimestamp(int(c[0]["value"]), timezone.utc).strftime("%Y-%m-%d")

    # 유튜브
    n_c = q("SELECT COUNT(*) n, SUM(comments_at IS NOT NULL) c FROM yt_videos WHERE keyword_id=?", (kid,))[0]
    yt = {"enabled": True, "official": bool(worker.yt_key()), "with_comments": n_c["c"] or 0, "months": {}, "top": [], "snapshots": [], "total": 0, "capped": 0}
    covered, capm = set(), set()
    wins = [r for r in q("SELECT start, end, status, capped, n, updated_at FROM yt_windows WHERE keyword_id=?", (kid,)) if r["status"] != "split"]
    for r in wins:
        ms = {m for m in months if r["start"][:7] <= m < r["end"][:7] or m == r["start"][:7]}
        covered |= ms
        # 그 달이 끝나고 35일 넘게 지나서 받은 값: 유튜브가 오래된 영상을 대부분 숨겨 실제보다 훨씬 적음 → 점선(비교 불가)
        if (r["updated_at"] or "")[:10] > (dt.date.fromisoformat(r["end"][:10]) + dt.timedelta(days=35)).isoformat():
            yt["capped"] += 1
            capm |= ms
    # 달마다 '마지막으로 받았을 때 본 영상'만 셈(예전에 본 것까지 쌓으면 자주 다시 받은 달만 2배로 튀었음)
    agg = {r["m"]: r for r in q(
        "WITH w AS MATERIALIZED (SELECT substr(start,1,7) wm, capped, n, strftime('%Y-%m-%dT%H:%M:%S', updated_at, '-3 hours') since "
        "FROM yt_windows WHERE keyword_id=? AND status!='split') "   # 창마다 한 번만 계산(예전엔 영상×창마다 다시 계산)
        "SELECT substr(v.published,1,7) m, CASE WHEN MAX(w.capped)=4 THEN MAX(w.n) ELSE COUNT(*) END n, "
        "CASE WHEN MAX(w.capped)=4 THEN SUM(v.views) * MAX(w.n) / COUNT(*) ELSE SUM(v.views) END v, SUM(v.comments) c, SUM(v.likes) l, "
        "SUM(v.comments_at IS NOT NULL) cn "
        "FROM yt_videos v JOIN w ON w.wm=substr(v.published,1,7) WHERE v.keyword_id=? AND v.updated_at >= w.since GROUP BY 1"
        if not worker.yt_key() else
        "SELECT substr(published,1,7) m, COUNT(*) n, SUM(views) v, SUM(comments) c, SUM(likes) l, "
        "SUM(comments_at IS NOT NULL) cn "
        "FROM yt_videos WHERE keyword_id=? GROUP BY 1", (kid,) if worker.yt_key() else (kid, kid))}
    for m in sorted(covered):
        r = agg.get(m)
        # 댓글 수는 그 달 영상의 95% 이상을 받았을 때만 보여 줌(덜 받은 달은 '없음')
        yt["months"][m] = ([r["n"], r["v"], r["c"] if (r["cn"] or 0) >= 0.95 * r["n"] else None] if r else [0, 0, 0]) + [int(m in capm)]   # 4번째: 얕게만 받은 달(곧 깊게 다시 받음)
    yt["top"] = [dict(r) for r in q(
        "SELECT video_id, title, channel, published, views, comments, likes FROM yt_videos "
        "WHERE keyword_id=? ORDER BY views DESC LIMIT 20", (kid,))]
    yt["channels"] = [dict(r) for r in q(
        "SELECT channel, COUNT(*) n, SUM(views) views FROM yt_videos WHERE keyword_id=? "
        "GROUP BY channel ORDER BY views DESC LIMIT 10", (kid,))]
    yt["snapshots"] = [dict(r) for r in q(
        "SELECT day, videos, views, comments FROM yt_snapshots WHERE keyword_id=? ORDER BY day DESC LIMIT 60", (kid,))]
    yt["total"] = n_c["n"]
    yt["filmot"] = {r["month"]: [r["n"], r["est"]] for r in q("SELECT month, n, est FROM yt_filmot WHERE keyword_id=? ORDER BY month", (kid,))}
    yt["daily"] = {r["day"]: [r["n"], r["age"]] for r in q("SELECT day, n, age FROM yt_daily WHERE keyword_id=? ORDER BY day", (kid,))}
    yt["title_m"] = title_months(kid, yt["daily"], yt["filmot"])

    tt_hist = [{"week": r["week"], "value": r["value"]} for r in q(
        "SELECT week, value FROM tt_history WHERE keyword_id=? ORDER BY week", (kid,))]
    tt = {}
    for r in q("SELECT tag, day, videos, views FROM tt_snapshots WHERE keyword_id=? ORDER BY day DESC", (kid,)):
        tt.setdefault(r["tag"], []).append({"day": r["day"], "videos": r["videos"], "views": r["views"]})

    dytag = json.loads((q("SELECT value FROM meta WHERE key=?", (f"dytag:{kid}",)) or [{"value": "null"}])[0]["value"])
    dysnap = [[r["day"], r["views"]] for r in q("SELECT day, views FROM dy_snapshots WHERE keyword_id=? AND tag=? ORDER BY day",
                                                 (kid, (dytag or {}).get("cid", "")))] if dytag else []

    ipd = {}
    for sb in {x_["name"].lower() for x_ in subs if x_["kind"] == "own"}:
        for r in q("SELECT month, ip, n FROM ip_counts WHERE sub=? ORDER BY month", (sb,)):
            ipd.setdefault(sb, {}).setdefault(r["month"], {})[r["ip"]] = r["n"]
    return {
        "dytag": dytag, "dysnap": dysnap,
        "ip": ipd,
        "tiktok": [{"tag": t, "rows": rows[:90]} for t, rows in tt.items()],
        "tiktok_history": tt_hist,
        "amz_terms": json.loads((q("SELECT value FROM meta WHERE key=?", (f"amzterms:{kid}",)) or [{"value": "{}"}])[0]["value"]),
        "tiktok_videos": json.loads((q("SELECT value FROM meta WHERE key=?", (f"ttvid:{kid}",)) or [{"value": "[]"}])[0]["value"]),
        "full": bool(q("SELECT 1 FROM meta WHERE key=?", (f"full:{kid}",))),
        "tiktok_mixed": k[0]["name"] in TT_MIXED,
        "tiktok_src": json.loads((q("SELECT value FROM meta WHERE key=?", (f"ttsrc:{kid}",)) or [{"value": "{}"}])[0]["value"]),
        "mentions_c": mentions_c,
        "youtube": yt,
        "global": glob,
        "id": kid, "keyword": k[0]["name"], "other": other.for_keyword(k[0]["name"]), "category": k[0]["category"], "country": k[0]["country"], "variants": terms, "months": months,
        "cur_month": months[-1], "days_elapsed": t.day, "today": t.isoformat(),
        "own": own, "mentions": mentions, "trends": trends,
        "ja": json.loads((q("SELECT value FROM meta WHERE key=?", (f"ja:{kid}",)) or [{"value": "null"}])[0]["value"]),
        "zh": json.loads((q("SELECT value FROM meta WHERE key=?", (f"zh:{kid}",)) or [{"value": "null"}])[0]["value"]),
        "trends_w": [{"gprop": g, "geo": geo, "points": {r["week"]: [r["value"], r["partial"]] for r in q(
            "SELECT week,value,partial FROM trends_w WHERE keyword_id=? AND gprop=? AND geo=? ORDER BY week", (kid, g, geo))}}
            for g, geo in (("web", "WW"), ("youtube", "WW"), ("web", "US"), ("youtube", "US"), ("web", "JA"), ("web", "JP"), ("youtube", "JP"), ("froogle", "WW"), ("amazon", "US"), ("douyin", "CN"), *(("pinterest", c) for c in worker.PIN_GEOS))],
        "subs": [dict(s) for s in subs],
        "candidates": [dict(r) for r in q(
            "SELECT name,score,hits FROM candidates WHERE keyword_id=? ORDER BY IFNULL(hits,0) DESC, score DESC", (kid,))],
    }


_ALERT = {"t": 0.0, "v": None}


def _highs(name, pts, cur, min_n=12, tie_ok=False, full=None):
    """pts: {기간: 값}. 마지막 완료 기간 값이 이전 최고를 넘으면 신고가, 최고의 95% 이상이면 근접."""
    ks = sorted(k for k, v in pts.items() if v is not None and k != cur)
    if len(ks) < min_n:
        return None
    last, v = ks[-1], pts[ks[-1]]
    prev = max(pts[k] for k in ks[:-1])
    top = max(prev, v)
    if top <= 0 or v <= 0:
        return None
    if tie_ok and v == prev:   # 검색 관심도(지수): 이전 최고와 같으면 '최고 타이'도 신고가로(예: 92 → 92)
        return {"metric": name, "kind": "high", "at": last, "value": v, "pct": 100, "series": full or {k: pts[k] for k in ks}, "prev": prev}
    if sum(1 for k in ks if pts[k] == top) >= 2:   # 최고값이 여러 달 같음 = 수집 한도에 걸린 값(진짜 신고가 아님)
        return None
    if v > prev:
        return {"metric": name, "kind": "high", "at": last, "value": v, "pct": 100, "series": full or {k: pts[k] for k in ks}, "prev": prev}
    if v >= 0.95 * top:
        return {"metric": name, "kind": "near", "at": last, "value": v, "pct": round(v / top * 100)}
    return None


def keyword_alerts(d):
    return base_alerts(d) + other_alerts(d)


def base_alerts(d):
    cur = d["cur_month"]
    out = []
    tw = {(t["gprop"], t["geo"]): t["points"] for t in d.get("trends_w", []) if t["points"]}
    for gp, label in (("web", "구글 검색"), ("youtube", "유튜브 검색")):
        w = tw.get((gp, "WW"))
        if w:   # 주간: 마지막 완료 주가 최근 2년(104주) 최고를 넘었나. 일본 브랜드는 일본(일본어 검색)도 보고 더 강한 쪽
            cands = []
            for pts in (w, tw.get((gp, "JP")) or (tw.get(("web", "JA")) if gp == "web" else None)):
                if pts:
                    done = {k: v[0] for k, v in sorted(pts.items()) if not v[1]}
                    dk = sorted(done)
                    w104 = [done[k] for k in dk[-52:]]
                    if sum(1 for v in w104 if not v) > 0.3 * len(w104):   # 최근 1년 중 0이 30% 넘게 = 검색량이 너무 적어 0/튐만 반복(신고가 판단 안 함)
                        continue
                    bad = {dk[i] for i in spike.lone_spikes([done[k] for k in dk])}   # 혼자 팍 튄 주는 전고점에서 뺌
                    cands.append(_highs(label, {k: done[k] for k in dk[-104:] if k not in bad}, None, 26, True, done))   # 차트는 5년 전부
            cands = [c for c in cands if c]
            if cands:
                out.append(max(cands, key=lambda c: (c["kind"] == "high", c["pct"])))
            continue
        s = {}   # (월별 대체 경로)
        for t in d["trends"]:
            if t["gprop"] == gp and t["geo"] == "WW":
                for m, (v, _p) in t["points"].items():
                    s[m] = s.get(m, 0) + v
        out.append(_highs(label, s, cur))
    pw = next((t["points"] for t in d.get("trends_w", []) if t["gprop"] == "pinterest" and t["geo"] == "US" and t["points"]), None)
    if pw:   # 핀터레스트 주간(미국, 최근 2년): 마지막 주가 지난 최고를 넘었나
        out.append(_highs("핀터레스트 검색", {k: v[0] for k, v in sorted(pw.items())}, None, 26, True))
    aw = next((t["points"] for t in d.get("trends_w", []) if t["gprop"] == "amazon" and t["points"]), None)
    if aw:   # 아마존 미국 검색량(월별 추정)
        out.append(_highs("아마존 검색", {k[:7]: v[0] for k, v in sorted(aw.items())}, None, 12))
    # 유튜브 영상 수는 아직 달마다 받은 깊이(1차 3페이지/2차 8페이지)가 달라 최근 달이 높게 나옴 → 2차가 끝날 때까지 알림에서 제외
    rp = {}
    for ms in d["own"].values():
        for m, v in ms.items():
            rp[m] = rp.get(m, 0) + v[0]
    for ms in d["mentions"].values():
        for m, by in ms.items():
            rp[m] = rp.get(m, 0) + sum(by.values())
    out.append(_highs("레딧 글 수", rp, cur))
    # 틱톡: 회사 해시태그 조회수(TickerTrends) — 키워드가 그 회사의 대표 브랜드일 때만(여러 브랜드가 섞이면 제외)
    tt = {r["week"]: r["value"] for r in d["tiktok_history"]}
    if (d.get("tiktok_src") or {}).get("unit") == "views" and d["keyword"] not in TT_MIXED:
        out.append(_highs("틱톡 조회수", tt, None, 26))
    if (d.get("tiktok_src") or {}).get("unit") == "exolyt":   # 해시태그 월별(마지막 달은 진행 중이라 빼고 비교)
        cm = d["cur_month"] + "-01"
        out.append(_highs("틱톡 조회수", tt, cm, 12))
    return [a for a in out if a]


def other_alerts(d):
    """기타 지표(월마트·해상 수입·스팀·로블록스, 12/15). 따로 갱신되는 표라 저장하지 않고 그때그때 봄."""
    out = []
    for name, pts, n, floor in _other_series(d):
        a = _highs(name, pts, d["cur_month"], n)
        if a and a.get("prev", floor) >= floor:
            out.append(a)
    return out


def _other_series(d):
    """키워드의 기타 지표 탭에 걸린 시계열. 진행 중인 달은 _highs/all_series 에서 뺌."""
    out = []
    for oid in (d.get("other") or "").split("+"):
        if oid:
            try:
                out += other.high_series(oid)
            except Exception as e:   # 표가 아직 없거나 DB가 바쁠 때 → 그 지표만 건너뜀
                print("other highs:", oid, e, flush=True)
    return out


def _wk_mom(pts):
    """주간 값 → (최고 대비 %, 전년 대비 %). 4주 평균으로 매끄럽게 한 뒤 최근 4주를 2년 최고·1년 전과 비교."""
    vals = [v for _, v in sorted(pts.items())]
    if len(vals) < 60:
        return None
    r4 = [sum(vals[i - 3:i + 1]) / 4 for i in range(3, len(vals))]
    last, mx = r4[-1], max(r4[-104:])
    if mx <= 0:
        return None
    prev = r4[-53] if len(r4) >= 53 else 0
    return round(last / mx * 100), (round((last / prev - 1) * 100) if prev > 0 else None)


def momentum(d):
    """기세 점수(0~100): 구글·유튜브 검색, 핀터레스트(미국), 틱톡, 일본 브랜드는 일본어 검색까지. 지표마다 0.6×(최근이 2년 최고의 몇 %) + 0.4×(전년 대비: +100%↑=100, 0%=50, −100%=0) → 평균."""
    series = []
    for t in d.get("trends_w", []):
        if t["points"] and (t["gprop"], t["geo"]) in (("web", "WW"), ("youtube", "WW"), ("pinterest", "US"), ("web", "JP"), ("youtube", "JP")):
            series.append({k: v[0] for k, v in t["points"].items() if not v[1]})
    if not any(t["gprop"] == "web" and t["geo"] == "JP" and t["points"] for t in d.get("trends_w", [])):
        ja = next((t for t in d.get("trends_w", []) if t["gprop"] == "web" and t["geo"] == "JA" and t["points"]), None)
        if ja:
            series.append({k: v[0] for k, v in ja["points"].items() if not v[1]})
    if (d.get("tiktok_src") or {}).get("unit") == "views" and d.get("tiktok_history"):
        last = max(r["week"] for r in d["tiktok_history"])
        if last >= (dt.date.today() - dt.timedelta(days=21)).isoformat():   # 3주 넘게 안 들어온 틱톡은 기세에서 뺌(멈춘 값이 점수를 끌어내림)
            series.append({r["week"]: r["value"] for r in d["tiktok_history"]})
    sc, nears, yoys = [], [], []
    if (d.get("tiktok_src") or {}).get("unit") == "exolyt" and d.get("tiktok_history"):   # 틱톡 해시태그 월별 조회수
        mp = {r["week"][:7]: r["value"] for r in d["tiktok_history"] if r["week"][:7] < d["cur_month"] and r["value"]}
        ms = sorted(mp)
        if len(ms) >= 13:
            last2 = (mp[ms[-1]] + mp[ms[-2]]) / 2            # 최근 2달 평균(완료된 달)
            near = last2 / max(mp.values()) * 100
            ago = [mp.get(m) for m in ms[-14:-12]]
            yoy = (last2 / (sum(ago) / len(ago)) - 1) * 100 if all(ago) else None
            ys = 50 if yoy is None else max(0, min(100, 50 + yoy / 2))
            sc.append(0.6 * min(100, near) + 0.4 * ys); nears.append(near)
            if yoy is not None:
                yoys.append(yoy)
    for pts in series:
        m = _wk_mom(pts)
        if not m:
            continue
        near, yoy = m
        ys = 50 if yoy is None else max(0, min(100, 50 + yoy / 2))
        sc.append(0.6 * min(100, near) + 0.4 * ys)
        nears.append(near)
        if yoy is not None:
            yoys.append(yoy)
    if not sc:
        return {"mom": None, "near": None, "yoy": None, "n": 0}
    return {"mom": round(sum(sc) / len(sc)), "near": round(sum(nears) / len(nears)),
            "yoy": round(sum(yoys) / len(yoys)) if yoys else None, "n": len(sc)}


@app.get("/api/alerts")
def alerts_get(request: Request):
    return _hot(request, "alerts")


def alerts():
    """지표별 신고가(최근 완료 기간이 역대 최고 초과) 또는 근접(최고의 95% 이상) 키워드.
    키워드마다 저장해 둔 결과(cache.py)를 모으기만 함 — 예전엔 부를 때마다 245개를 다시 계산해 2~4분 걸렸음."""
    if _ALERT["v"] is not None and time.time() - _ALERT["t"] < 60:
        return _ALERT["v"]
    inf, ids = cache.infos(), [r["id"] for r in q("SELECT id FROM keywords")]
    old = {}
    if len(inf) < len(ids):   # 아직 계산 안 된 키워드는 마지막으로 저장해 둔 결과로
        r = q("SELECT value FROM meta WHERE key='alerts_cache'")
        old = {r["id"]: r for r in json.loads(r[0]["value"])} if r else {}
    res = []
    for kid in ids:
        i = inf.get(kid)
        if not i:
            if kid in old:
                res.append(old[kid])
            continue
        a = i["alerts"] + [{k: v for k, v in z.items() if k != "series"} for z in (other_alerts(i) if i["other"] else [])]
        if a:
            res.append({"id": kid, "keyword": i["keyword"], "category": i["category"], "alerts": a,
                        "highs": sum(z["kind"] == "high" for z in a)})
    res.sort(key=lambda r: (-r["highs"], -len(r["alerts"]), r["keyword"]))
    _ALERT.update(t=time.time(), v=res, full=len(inf) >= len(ids) * 0.9)
    return res


def _alerts_save():
    """저장(아직 계산 안 된 키워드용)은 뒤에서만 — 화면 요청이 쓰기 잠금을 기다리다 서버를 새로 올린 직후 6~15초 걸렸음."""
    v = _ALERT["v"]
    if v is not None and _ALERT.get("full") and v != _ALERT.get("saved"):
        x("INSERT OR REPLACE INTO meta VALUES('alerts_cache',?,?)", (json.dumps(v, ensure_ascii=False), time.time()))
        _ALERT["saved"] = v


def refresh_rank():
    """수집 순서: 점수 50 초과 키워드 먼저(그 안에서 신고가 → 근접 → 점수 순), 그다음 나머지."""
    try:
        ks = keywords()
        al = {r["id"]: r for r in alerts()}
        # 점수 50 초과 키워드 먼저(그 안에서 신고가 → 근접 → 점수 순), 그다음 나머지
        ks.sort(key=lambda k: (k["score"] <= 50, -(al.get(k["id"], {}).get("highs", 0) > 0), -(k["id"] in al), -k["score"]))
        x("BEGIN")
        x("DELETE FROM krank")
        for i, k in enumerate(ks):
            x("INSERT INTO krank VALUES(?,?)", (k["id"], i))
        x("COMMIT")
    except Exception:
        pass


def _mention_full(d):
    """레딧 언급이 2023-01부터 지난달까지 거의 다 채워졌는지(덜 찬 상태의 '신고가'는 착시라 알림 안 함)."""
    done = [m for m in d["months"] if "2023-01" <= m < d["cur_month"]]
    ms = d.get("mentions") or {}
    return bool(ms) and all(len([m for m in v if m in done]) >= len(done) - 1 for v in ms.values())


MONTHLY_METRICS = ("레딧 글 수", "틱톡 조회수", "아마존 검색")


def _period_end(at, metric=""):
    """신고가 기간이 끝난 날(처음 기록할 때 언제 났는지 추정용). 월 단위 지표는 다음 달 1일, 주 단위는 7일 뒤."""
    d = dt.date.fromisoformat(at if len(at) == 10 else at + "-01")
    if len(at) == 7 or (metric in MONTHLY_METRICS and at.endswith("-01")):
        y, m = d.year + (d.month == 12), d.month % 12 + 1
        return dt.date(y, m, 1).isoformat()
    return (d + dt.timedelta(days=7)).isoformat()


def tg_job():
    """30분마다: 새 신고가를 기록(언제 처음 잡혔는지)하고, 텔레그램 토큰이 있으면 보냄."""
    try:
        items = []
        for r in alerts():
            for a in r["alerts"]:
                if a["kind"] != "high":
                    continue
                if a["metric"] == "레딧 글 수" and not (cache.infos().get(r["id"]) or {}).get("mfull"):
                    continue
                items.append((r["id"], r["keyword"], a["metric"], a["at"]))
        first = not q("SELECT 1 FROM high_log LIMIT 1")
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        if not first and not q("SELECT 1 FROM meta WHERE key='tg_other_init'"):
            # 기타 지표를 알림에 처음 넣을 때(12/15): 이미 떠 있던 신고가는 '본 것'으로만(한꺼번에 몰려 오지 않게)
            om = [i for i in items if i[2] in other.HIGH_NAMES]
            for kid, kw, m, at in om:
                x("INSERT OR IGNORE INTO high_log VALUES(?,?,?,?,?,?,1)", (f"{kid}|{m}|{at}", kid, kw, m, at, _period_end(at, m)))
            raw = tg._meta("tg_seen")
            if raw is not None:
                tg._put("tg_seen", json.dumps(sorted(set(json.loads(raw)) | {f"{k}|{m}|{a}" for _, k, m, a in om}), ensure_ascii=False))
            x("INSERT OR REPLACE INTO meta VALUES('tg_other_init',?,?)", (str(len(om)), time.time()))
            print(f"tg: 기타 지표 신고가 {len(om)}건은 이미 떠 있던 것으로 표시", flush=True)
        from . import topics
        shift = [i for i in items if topics.quiet(i[0], i[2], i[3])]   # 구글 값을 검색어에서 주제로 바꾸는 순간 생긴 신고가: 새 소식이 아니니 '본 것'으로만
        if shift and not first:
            for kid, kw, m, at in shift:
                x("INSERT OR IGNORE INTO high_log VALUES(?,?,?,?,?,?,1)", (f"{kid}|{m}|{at}", kid, kw, m, at, _period_end(at, m)))
            raw = tg._meta("tg_seen")
            if raw is not None:
                tg._put("tg_seen", json.dumps(sorted(set(json.loads(raw)) | {f"{k}|{m}|{a}" for _, k, m, a in shift}), ensure_ascii=False))
            items = [i for i in items if i not in shift]
        for kid, kw, m, at in items:
            if first:   # 처음 켤 때 이미 있던 신고가: 기간이 끝난 날로 추정
                x("INSERT OR IGNORE INTO high_log VALUES(?,?,?,?,?,?,1)", (f"{kid}|{m}|{at}", kid, kw, m, at, _period_end(at, m)))
            else:
                x("INSERT OR IGNORE INTO high_log VALUES(?,?,?,?,?,?,0)", (f"{kid}|{m}|{at}", kid, kw, m, at, now))
        if tg._tok():
            tg.notify(items, high_charts)
    except Exception:
        pass


@app.get("/tg")
def tg_page():
    return FileResponse(C.ROOT / "static" / "tg.html")


@app.post("/api/settings/telegram")
def set_tg(body: KeyIn):
    """BotFather에서 받은 봇 토큰 등록(확인 후 저장) → 봇 주소를 돌려줌(거기서 시작 누르면 채팅 자동 등록)."""
    key = body.key.strip()
    try:
        me = requests.get(f"https://api.telegram.org/bot{key}/getMe", timeout=20).json()
    except Exception as e:
        raise HTTPException(400, f"확인 실패: {e}")
    if not me.get("ok"):
        raise HTTPException(400, "토큰이 맞지 않아요. BotFather가 준 값을 통째로 붙여 넣어 주세요.")
    x("INSERT OR REPLACE INTO meta VALUES('tg_token',?,?)", (key, time.time()))
    return {"ok": True, "bot": me["result"]["username"]}


@app.get("/api/tg_state")
def tg_state():
    """봇 연결 상태: 토큰 있음·봇 이름·등록된 채팅 수(채팅은 봇에게 시작을 누르면 등록됨)."""
    if not tg._tok():
        return {"token": False}
    me = tg._call("getMe").get("result") or {}
    ids = tg.chats()
    return {"token": True, "bot": me.get("username"), "chats": len(ids)}


def all_series(d):
    """채널별 시계열(텔레그램 '다른 채널 현황'용): {지표: {기간: 값}} — keyword_alerts 와 같은 출처."""
    out, cur = {}, d["cur_month"]
    tw = {(t["gprop"], t["geo"]): t["points"] for t in d.get("trends_w", []) if t["points"]}
    for gp, label in (("web", "구글 검색"), ("youtube", "유튜브 검색")):
        if tw.get((gp, "WW")):
            out[label] = {k: v[0] for k, v in tw[(gp, "WW")].items() if not v[1]}
    if tw.get(("pinterest", "US")):
        out["핀터레스트 검색"] = {k: v[0] for k, v in tw[("pinterest", "US")].items()}
    aw = next((t["points"] for t in d.get("trends_w", []) if t["gprop"] == "amazon" and t["points"]), None)
    if aw:
        out["아마존 검색"] = {k[:7]: v[0] for k, v in aw.items()}
    rp = {}
    for ms in d["own"].values():
        for m, v in ms.items():
            rp[m] = rp.get(m, 0) + v[0]
    for ms in d["mentions"].values():
        for m, by in ms.items():
            rp[m] = rp.get(m, 0) + sum(by.values())
    rp.pop(cur, None)
    if sum(rp.values()) > 0:
        out["레딧 글 수"] = rp
    tt = {r["week"]: r["value"] for r in d["tiktok_history"]}
    unit = (d.get("tiktok_src") or {}).get("unit")
    if tt and (unit == "views" and d["keyword"] not in TT_MIXED or unit == "exolyt"):
        tt.pop(cur + "-01", None)
        out["틱톡 조회수"] = {k: v for k, v in tt.items() if v}   # 0 = 그 주 못 받음(빈 값) → 빼야 톱니 모양이 안 생김
    for name, pts, _n, _f in _other_series(d):
        p = {k: v for k, v in pts.items() if k != cur and v is not None}
        if p and name not in out:
            out[name] = p
    return {m: p for m, p in out.items() if len(p) >= 8 and max(p.values()) > 0}


ORDER = ["구글 검색", "유튜브 검색", "틱톡 조회수", "레딧 글 수", "핀터레스트 검색", "아마존 검색", *other.HIGH_NAMES]


def high_charts(kid, metrics):
    """텔레그램 차트용: (신고가 지표들 [(지표, 시점, {기간: 값}, 전고점)], 나머지 채널 [(지표, {기간: 값})])."""
    d = build(kid)
    hi = [(a["metric"], a["at"], a["series"], a.get("prev")) for a in keyword_alerts(d)
          if a["kind"] == "high" and a.get("series")]   # 새로 뜬 것뿐 아니라 지금 신고가 상태인 채널 전부
    hi.sort(key=lambda h: (h[0] not in metrics, ORDER.index(h[0]) if h[0] in ORDER else 9))   # 새로 뜬 채널 먼저
    done = {h[0] for h in hi}
    rest = [(m, p) for m, p in sorted(all_series(d).items(), key=lambda x: ORDER.index(x[0]) if x[0] in ORDER else 9) if m not in done]
    return hi, rest


@app.post("/api/tg_test_highs")
def tg_test_highs(limit: int = 100, standing: int = 0):
    """시험: 지금 떠 있는 신고가 전부를 (본 것 표시는 안 하고) 차트와 함께 보냄."""
    log = [dict(r) for r in q("SELECT keyword_id, keyword, metric, at, seen_at FROM high_log WHERE est=0 ORDER BY seen_at DESC")]
    if standing:   # 봇 연결 전부터 떠 있어 안 보낸 신고가(지금도 신고가인 것)
        sent = {(r["keyword_id"], r["metric"], r["at"]) for r in log}
        items = [(k["id"], k["keyword"], a["metric"], a["at"]) for k in alerts() for a in k["alerts"]
                 if a["kind"] == "high" and (k["id"], a["metric"], a["at"]) not in sent][:limit]
        threading.Thread(target=tg.send, args=(items, high_charts, ""), daemon=True).start()
        return {"ok": True, "items": len(items), "keywords": len({i[0] for i in items})}
    day = log[0]["seen_at"][:10] if log else ""
    items = [(r["keyword_id"], r["keyword"], r["metric"], r["at"]) for r in log if r["seen_at"][:10] == day][:limit]   # 사이트 '신고가 기록'의 가장 최근 날짜 묶음
    threading.Thread(target=tg.send, args=(items, high_charts, ""), daemon=True).start()
    return {"ok": True, "items": len(items)}


@app.get("/api/tg_chart_preview")
def tg_chart_preview(kid: int, which: int = 0):
    """차트 그림 미리보기(PNG)."""
    from . import tgchart
    d = build(kid)
    hi, rest = high_charts(kid, {a["metric"] for a in keyword_alerts(d)})
    if not hi:
        raise HTTPException(404, "신고가 없음")
    pngs = tgchart.render_svgs([tgchart.svg(d["keyword"], hi)] + ([tgchart.svg_others(d["keyword"], rest)] if rest else []))
    return Response(pngs[min(which, len(pngs) - 1)], media_type="image/png")


@app.get("/api/joint")
def joint_get(names: str, g: str = "web", geo: str = "WW", basis: str = "", last: int = 0):
    """크기 비교 — 어떤 조합이든 저장된 값으로 바로. 아직 못 잰 키워드는 missing 에 넣고 뒤에서 그것만 받음."""
    if geo not in ("WW", "US"):
        raise HTTPException(400, "전세계·미국만")
    out = joint.get([n for n in names.split("|") if n][:40], geo, basis=basis)
    if last:   # 점검용: 마지막 몇 주 평균만
        out["series"] = {n: round(sum(list(s.values())[-last:]) / last, 1) for n, s in out["series"].items()}
    return out


@app.get("/api/topics")
def topics_list(todo: int = 0, names: str = ""):
    """점검용: 키워드별 구글 주제 후보. todo=1 이면 아직 고르지 않은 것만 세 개씩, names=a|b 면 그 키워드(다르게 불러 본 것 포함)만."""
    from . import topics
    return topics.cands(bool(todo), [n for n in names.split("|") if n])


@app.get("/api/topics/raw")
def topics_raw(names: str, geo: str = "WW"):
    """점검용: 같은 요청에서 받은 주제와 검색어 값(분기 평균)."""
    from . import topics
    return {n: topics.raw(n, geo) for n in names.split("|")[:20]}


@app.get("/api/topics/audit")
def topics_audit():
    """점검용: 고르지 않은 같은 이름의 주제 · 이름 자체를 안 재는 키워드."""
    from . import topics
    return topics.audit()


@app.get("/api/topics/state")
def topics_state():
    """점검용: 주제로 바뀐 것과 검색어로 남은 것."""
    from . import topics
    return topics.state()


@app.get("/api/joint/state")
def joint_state(geo: str = "WW"):
    """점검용: 크기 비교로 이어진 키워드 수, 키워드별 크기, 예전 묶음 결과와 비교."""
    return joint.state(geo if geo in joint.GEOS else "WW")


# ── 더우인 브랜드 순위(업종 전체·급등) ───────────────────
@app.get("/douyin")
def douyin_page(request: Request):
    return _packed(request, *_DOUYIN, "text/html; charset=utf-8")


@app.get("/api/douyin_week")
def douyin_week_data(request: Request, k: str = "s"):
    """눌러서 보는 주간 차트 자료를 한꺼번에: s 검색 지수, r 순위."""
    from . import douyin_brand
    return _packed(request, *douyin_brand.packed(_pack, "r" if k == "r" else "s"), "application/json")


@app.get("/api/dyget")
def dyget_state(full: int = 0):
    """더우인 지수 자동 받기 상태(읽기만)."""
    from . import dyget
    d = dyget.load()
    return {"state": dyget.STATE, "n": len(d), "words": d if full else {k: [v["at"], len(v["w"]), max(v["w"], default=None)] for k, v in d.items()}}


@app.get("/api/dyget/words")
def dyget_words(k: str = "rel"):
    """점검용: 연관 검색어(rel)·고점 날 실제 검색어(spike). 읽기만."""
    from . import dyget
    return dyget._read(dyget.FS if k == "spike" else dyget.FR)


@app.get("/api/douyin_brand")
def douyin_brand_data(request: Request):
    from . import douyin_brand
    return _packed(request, *douyin_brand.packed(_pack), "application/json")


# ── 추가 후보 ──────────────────────────────────────────
@app.get("/cands")
def cands_page():
    """화면은 없앰(후보는 대화로 정함). 모으는 일과 아래 API 는 그대로."""
    return RedirectResponse("/")


@app.get("/api/trend_cands")
def trend_cands(status: str = "new", limit: int = 200):
    tr = discover.tracked()
    out = []
    for r in q("SELECT * FROM trend_cands WHERE status=? ORDER BY score DESC, last_seen DESC LIMIT ?", (status, limit * 2)):
        if status == "new" and discover._known(r["term"], tr):   # 그 사이 추가한 키워드는 빼기
            continue
        d = dict(r)
        d["sources"] = [{"src": k, "name": discover.NAME.get(k, k), **v} for k, v in json.loads(r["sources"]).items()]
        if status == "new" and all(s["src"] in discover.WEAK for s in d["sources"]):
            continue
        out.append(d)
    run = (q("SELECT value FROM meta WHERE key='discover_run'") or [{"value": None}])[0]["value"]
    return {"items": out[:limit], "last_run": run}


class CandIn(BaseModel):
    source: str
    items: list[dict]   # [{term, desc, companies?}]


@app.post("/api/trend_cands")
def trend_cands_add(body: CandIn):
    """Claude 주간 점검(TickerTrends·아마존·수출 등)이 찾은 후보를 올림."""
    rows = [(i["term"], i.get("desc", ""), {}) for i in body.items if i.get("term")]
    comp = {discover._nz(i["term"]): i.get("companies") for i in body.items if i.get("companies")}
    return {"ok": True, "saved": discover.save(body.source, rows, comp)}


class TermIn(BaseModel):
    term: str
    status: str = "dismissed"


@app.post("/api/trend_cands/status")
def trend_cands_status(body: TermIn):
    x("UPDATE trend_cands SET status=? WHERE term=?", (body.status, discover._nz(body.term)))
    return {"ok": True}


@app.post("/api/trend_cands/rename")
def trend_cands_rename(old: str, new: str):
    x("UPDATE trend_cands SET term=? WHERE term=?", (new, old))
    return {"ok": True}


@app.post("/api/trend_cands/run")
def trend_cands_run(only: str = "", sync: int = 0):
    if sync:   # 확인용: 바로 돌려 결과(출처별) 돌려줌
        discover.run(set(only.split(",")) if only else None)
        return trend_cands_stats()
    threading.Thread(target=discover.run, args=(set(only.split(",")) if only else None,), daemon=True).start()
    return {"ok": True}


@app.get("/api/debug/pin_trends")
def debug_pin_trends(path: str = "top_trends_filtered/", qs: str = ""):
    """핀터레스트 트렌드 급상승 목록 주소 확인용(trends.pinterest.com만)."""
    import urllib.parse
    r = requests.get("https://trends.pinterest.com/" + path.lstrip("/"), params=dict(urllib.parse.parse_qsl(qs)),
                     headers={**discover.UA, "Referer": "https://trends.pinterest.com/", "Accept": "application/json, text/plain, */*"}, timeout=30)
    return {"status": r.status_code, "ctype": r.headers.get("content-type"), "head": r.text[:1500]}


@app.get("/api/trend_cands/stats")
def trend_cands_stats():
    return json.loads((q("SELECT value FROM meta WHERE key='discover_stats'") or [{"value": "{}"}])[0]["value"])


@app.post("/api/trend_cands/cleanup")
def trend_cands_cleanup(only_src: str = ""):
    """지금 규칙(추적 이름 포함·질문형·행사어)에 안 맞는 후보 지우기. only_src: 그 출처에서만 잡힌 후보도 지움(규칙 바꾼 뒤 다시 받기)."""
    tr, n = discover.tracked(), 0
    for r in q("SELECT term, sources FROM trend_cands WHERE status='new'"):
        if discover._known(r["term"], tr) or not discover._brandish(r["term"]) or (only_src and set(json.loads(r["sources"])) == {only_src}):
            x("DELETE FROM trend_cands WHERE term=?", (r["term"],)); n += 1
    return {"deleted": n}


def _deep():
    """점검용: 메모리에 큰 자리를 차지하는 것(MB). 모듈 전역마다 따라가며 더함."""
    import gc
    import re
    import sys
    seen, out = set(), []
    for mn, m in sorted(sys.modules.items()):
        if mn.startswith("app"):
            for k, v in list(vars(m).items()):
                if isinstance(v, (dict, list, set, tuple, str, bytes)) and not k.startswith("__"):
                    n, st = 0, [v]
                    while st:
                        o = st.pop()
                        if id(o) not in seen:
                            seen.add(id(o))
                            n += sys.getsizeof(o)
                            st += [*o.keys(), *o.values()] if isinstance(o, dict) else o if isinstance(o, (list, set, tuple, frozenset)) else ()
                    if n > 200000:
                        out.append([round(n / 1e6, 1), f"{mn}.{k}"])
    maps, name = {}, ""
    for ln in open("/proc/self/smaps"):
        h = re.match(r"[0-9a-f]+-[0-9a-f]+ \S+ \S+ \S+ \S+\s*(.*)", ln)
        if h:
            name = h[1] if h[1].startswith("[") else "lib" if h[1] else "mmap"
        elif ln.startswith("Anonymous:"):
            maps[name] = maps.get(name, 0) + int(ln.split()[1])
    return {"big": sorted(out, reverse=True)[:12], "anon": {k: v >> 10 for k, v in maps.items() if v > 1024}, "objects": len(gc.get_objects()),
            "blocks": sys.getallocatedblocks(), "modules": len(sys.modules)}


@app.get("/api/usage")
def usage(deep: int = 0):
    """서버가 지금 쓰는 자원: 메모리(MB)·누적 CPU 초·켜진 시간·일 대기열(요금 줄이기 점검용)."""
    def rd(p):
        try:
            return open(p).read()
        except OSError:
            return ""
    rss = next((int(l.split()[1]) // 1024 for l in rd("/proc/self/status").splitlines() if l.startswith("VmRSS")), None)
    st = rd("/proc/self/stat").split()
    tck = os.sysconf("SC_CLK_TCK")
    cpu = (int(st[13]) + int(st[14]) + int(st[15]) + int(st[16])) / tck if len(st) > 16 else None
    cg = rd("/sys/fs/cgroup/memory.current").strip() or rd("/sys/fs/cgroup/memory/memory.usage_in_bytes").strip()
    cgcpu = next((int(l.split()[1]) / 1e6 for l in rd("/sys/fs/cgroup/cpu.stat").splitlines() if l.startswith("usage_usec")), None)
    return {**({"deep": _deep()} if deep else {}), "rss_mb": rss, "cpu_s": cpu, "cg_mem_mb": int(cg) // 2**20 if cg.isdigit() else None, "cg_cpu_s": cgcpu,
            "cg_mb": {k: v >> 20 for k, v in mem.stat().items()}, "file_drop": mem.last,
            "uptime_s": float(rd("/proc/uptime").split()[0]) if rd("/proc/uptime") else None, "threads": threading.active_count(),
            "jobs": {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")},
            "running": [f'{j["kind"]}:{j["keyword_id"]}' for j in worker.state.get("running", {}).values()]}


@app.get("/api/high_log")
def high_log(request: Request, limit: int = 200):
    return _hot(request, "high_log") if limit == 200 else high_rows(limit)


def high_rows(limit=200):
    """신고가가 언제 잡혔는지 기록(최신 순)."""
    return [dict(r) for r in q("SELECT keyword_id, keyword, metric, at, seen_at, est FROM high_log "
                               "ORDER BY seen_at DESC, at DESC LIMIT ?", (limit,))]


@app.post("/api/tg_test")
def tg_test():
    """텔레그램 연결 확인: 등록된 채팅 수와 시험 메시지 결과."""
    if not tg._tok():
        return {"ok": False, "why": "TELEGRAM_BOT_TOKEN 없음"}
    ids = tg.chats()
    sent = [tg._call("sendMessage", chat_id=c, text="트렌드 사무라이 알림 시험 ✅").get("ok") for c in ids]
    return {"ok": True, "chats": len(ids), "sent": sent}


@app.get("/api/keywords/{kid}/data")
def data(kid: int, request: Request, fresh: int = 0, lite: int = 0):
    """저장해 둔 화면 자료를 바로 줌(다시 계산은 cache.py 가 뒤에서). fresh=1: 방금 고친 것까지 계산해서. lite=1: 비교 차트용."""
    if not q("SELECT 1 FROM keywords WHERE id=?", (kid,)):
        raise HTTPException(404)
    gz, tag = cache.body(kid, bool(fresh), bool(lite), seen=not lite)
    return _packed(request, gz, f'"{tag}{"-lite" if lite else ""}"', "application/json")


@app.get("/api/cache")
def cache_state():
    """점검용: 저장된 화면 자료 수, 다시 계산할 것, 계산이 오래 걸리는 키워드."""
    return cache.state()


# ── 5) 내보내기: CSV (속성은 별도 열) ───────────────────────
@app.get("/api/keywords/{kid}/export.csv")
def export_csv(kid: int):
    d = build(kid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["keyword", "metric", "source", "subreddit", "variant", "region", "month",
                "value", "days", "daily_avg", "in_progress", "note"])

    def days(m):
        return d["days_elapsed"] if m == d["cur_month"] else calendar.monthrange(int(m[:4]), int(m[5:]))[1]

    for sub, ms in d["own"].items():
        for m, (p, c) in ms.items():
            for metric, v in (("comments", c), ("posts", p)):
                w.writerow([d["keyword"], metric, "arctic-shift", sub, "", "", m, v, days(m),
                            round(v / days(m), 2), int(m == d["cur_month"]), "하루 평균은 자체 계산"])
    for sub, ms in d["mentions"].items():
        for m, by in ms.items():
            for term, v in by.items():
                w.writerow([d["keyword"], "mention_posts", "arctic-shift", sub, term, "", m, v, days(m),
                            round(v / days(m), 3), int(m == d["cur_month"]), "제목에 단어 포함된 글"])
    for kind, metric in (("comment", "reddit_wide_mention_comments"), ("submission", "reddit_wide_mention_posts")):
        for m, c in sorted(d["global"][kind].items()):
            w.writerow([d["keyword"], metric, "PullPush", "(전체)", "", "", m, c["total"], "", "", c["partial"],
                        "레딧 전체, 변형 합산(중복 제거)"])
            w.writerow([d["keyword"], metric, "PullPush", "(전용 서브레딧 제외)", "", "", m, c["total"] - c["own"],
                        "", "", c["partial"], "레딧 전체에서 전용 서브레딧을 뺀 값"])
    for m, (n, v, c) in sorted(d["youtube"]["months"].items()):
        for metric, val, note in (("youtube_videos_uploaded", n, "그 달에 올라온 영상 수"),
                                  ("youtube_views_of_uploads", v, "그 달에 올라온 영상의 현재 누적 조회수")):
            w.writerow([d["keyword"], metric, "YouTube", "", "", "", m, "" if val is None else val, "", "",
                        int(m == d["cur_month"]), note])
    for t in d["tiktok"]:
        for r in t["rows"]:
            w.writerow([d["keyword"], "tiktok_hashtag_posts_total", "TikTok", "", "#" + t["tag"], "", r["day"],
                        r["videos"], "", "", "", "그날까지의 누적 게시물 수"])
            w.writerow([d["keyword"], "tiktok_hashtag_views_total", "TikTok", "", "#" + t["tag"], "", r["day"],
                        r["views"], "", "", "", "그날까지의 누적 조회수"])
    for s in d["trends"]:
        for m, (v, partial) in s["points"].items():
            w.writerow([d["keyword"], f"search_interest_{s['gprop']}", "Google Trends", "", s["term"],
                        s["geo"], m, v, "", "", partial, "0~100 지수, 같은 요청 안에서만 비교 가능"])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="keyword-{kid}.csv"'})
