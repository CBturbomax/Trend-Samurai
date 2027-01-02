import sqlite3
import threading
import time
from pathlib import Path

from .config import DB_PATH

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS keywords(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE, created_at TEXT);
CREATE TABLE IF NOT EXISTS variants(
  keyword_id INTEGER, term TEXT, PRIMARY KEY(keyword_id, term));
CREATE TABLE IF NOT EXISTS subreddits(
  keyword_id INTEGER, name TEXT, kind TEXT,          -- own | mention
  PRIMARY KEY(keyword_id, name));
CREATE TABLE IF NOT EXISTS candidates(
  keyword_id INTEGER, name TEXT, score INTEGER, PRIMARY KEY(keyword_id, name));
CREATE TABLE IF NOT EXISTS sub_monthly(
  sub TEXT, month TEXT, posts INTEGER, comments INTEGER, updated_at TEXT,
  PRIMARY KEY(sub, month));
CREATE TABLE IF NOT EXISTS mention_windows(
  sub TEXT, term TEXT, start TEXT, end TEXT,
  count INTEGER, status TEXT,                        -- done | open(진행 중인 달) | split
  updated_at TEXT, PRIMARY KEY(sub, term, start, end));
CREATE TABLE IF NOT EXISTS trends(
  batch TEXT, term TEXT, gprop TEXT, geo TEXT, month TEXT,
  value REAL, partial INTEGER, adjusted INTEGER DEFAULT 0, updated_at TEXT,
  PRIMARY KEY(batch, term, month));
CREATE TABLE IF NOT EXISTS global_counts(             -- 레딧 전체 언급: 서브레딧별 건수
  keyword_id INTEGER, kind TEXT, month TEXT, sub TEXT, count INTEGER,
  PRIMARY KEY(keyword_id, kind, month, sub));
CREATE TABLE IF NOT EXISTS global_months(
  keyword_id INTEGER, kind TEXT, month TEXT, status TEXT,   -- done | open(아카이브가 이 달 중간까지만 있음)
  total INTEGER, updated_at TEXT, PRIMARY KEY(keyword_id, kind, month));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS high_log(k TEXT PRIMARY KEY, keyword_id INTEGER, keyword TEXT, metric TEXT, at TEXT, seen_at TEXT, est INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS yt_videos(
  keyword_id INTEGER, video_id TEXT, published TEXT, title TEXT, channel TEXT,
  views INTEGER, likes INTEGER, comments INTEGER, updated_at TEXT,
  PRIMARY KEY(keyword_id, video_id));
CREATE TABLE IF NOT EXISTS yt_windows(
  keyword_id INTEGER, start TEXT, end TEXT, status TEXT,    -- done | open | split
  n INTEGER, capped INTEGER DEFAULT 0, updated_at TEXT, PRIMARY KEY(keyword_id, start, end));
CREATE TABLE IF NOT EXISTS yt_snapshots(                    -- 매일 기록하는 누적값 → 앞으로의 진짜 증가 추세
  keyword_id INTEGER, day TEXT, videos INTEGER, views INTEGER, comments INTEGER,
  PRIMARY KEY(keyword_id, day));
CREATE TABLE IF NOT EXISTS tt_history(                       -- 틱톡 활동 지수(주간, 과거 2년) — MCP(TickerTrends) 경유로 채움
  keyword_id INTEGER, week TEXT, value REAL, PRIMARY KEY(keyword_id, week));
CREATE TABLE IF NOT EXISTS tt_snapshots(                    -- 틱톡 해시태그 누적값(매일 기록)
  keyword_id INTEGER, tag TEXT, day TEXT, videos INTEGER, views INTEGER,
  PRIMARY KEY(keyword_id, tag, day));
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, keyword_id INTEGER, kind TEXT,   -- totals | trends | mention | discover
  sub TEXT, term TEXT, month TEXT, start TEXT, end TEXT, gprop TEXT, geo TEXT,
  status TEXT DEFAULT 'queued',                      -- queued | running | done | hold | failed
  tries INTEGER DEFAULT 0, next_at REAL DEFAULT 0, msg TEXT DEFAULT '',
  priority INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS trends_w(keyword_id INTEGER, gprop TEXT, geo TEXT, week TEXT, value REAL, partial INTEGER, updated_at TEXT, PRIMARY KEY(keyword_id,gprop,geo,week));   -- 구글 트렌드 주간(최근 5년, 표기 합)
CREATE TABLE IF NOT EXISTS dy_snapshots(keyword_id INTEGER, tag TEXT, day TEXT, views INTEGER, at REAL, PRIMARY KEY(keyword_id,tag,day));   -- 더우인 화제 누적 조회수(매일 기록, 로그인 없는 공개값)
CREATE TABLE IF NOT EXISTS krank(keyword_id INTEGER PRIMARY KEY, rank INTEGER);   -- 수집 순서용 키워드 순위(인기·신고가)
CREATE TABLE IF NOT EXISTS ip_counts(sub TEXT, month TEXT, ip TEXT, n INTEGER, updated_at TEXT, PRIMARY KEY(sub,month,ip));   -- 전용 커뮤니티 글을 IP(작품)별로 센 것(_total=전체 글, _none=IP 없음)
CREATE TABLE IF NOT EXISTS yt_daily(keyword_id INTEGER, day TEXT, n INTEGER, pages INTEGER, age INTEGER, updated_at TEXT, PRIMARY KEY(keyword_id,day));   -- 유튜브 하루 업로드 수(그 날짜 하루만 검색해 끝까지 셈, age=센 날까지 지난 일수)
CREATE TABLE IF NOT EXISTS yt_filmot(keyword_id INTEGER, month TEXT, n INTEGER, est INTEGER, updated_at TEXT, PRIMARY KEY(keyword_id,month));   -- Filmot(유튜브 영상 기록 보관 사이트)에서 센 월별 업로드 수(제목 기준, est=1이면 표본 날짜로 추정)
CREATE TABLE IF NOT EXISTS trend_cands(term TEXT PRIMARY KEY, sources TEXT, companies TEXT, first_seen TEXT, last_seen TEXT, status TEXT DEFAULT 'new', score REAL DEFAULT 0);   -- '추가 후보': 아직 추적 안 하는데 뜨는 검색어(출처별 근거)
CREATE INDEX IF NOT EXISTS jobs_pick ON jobs(status, priority, month);
CREATE INDEX IF NOT EXISTS jobs_kid ON jobs(keyword_id, status);   -- 화면의 진행 상황(/api/status)이 몇 초마다 키워드별로 센다 — 없으면 매번 jobs 전체를 훑었다(12/05 CPU 상시 0.12)
"""


def conn() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")   # 저장할 때마다 디스크를 기다리지 않음(WAL 에서는 이래도 파일이 깨지지 않음)
        c.execute("PRAGMA cache_size=-256")   # 줄(스레드) 스무 개가 저마다 2MB 씩 DB 조각을 쥐던 것 → 0.25MB(12/29 메모리 요금). 자주 읽는 곳은 OS 가 파일째 기억함
        _local.c = c
    return c


def init():
    conn().executescript(SCHEMA)
    for col in ("category", "country"):   # 키워드 묶음(카테고리·국가)
        try:
            conn().execute(f"ALTER TABLE keywords ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    try:  # 추천 서브레딧에서 최근 1년간 키워드가 실제로 언급된 글 수
        conn().execute("ALTER TABLE candidates ADD COLUMN hits INTEGER")
    except sqlite3.OperationalError:
        pass
    try:  # 댓글 수를 마지막으로 받은 시각(키 없는 방식에서 영상별로 따로 받음)
        conn().execute("ALTER TABLE yt_videos ADD COLUMN comments_at TEXT")
    except sqlite3.OperationalError:
        pass
    # 서버가 꺼질 때 돌던 작업은 다시 대기열로
    conn().execute("UPDATE jobs SET status='queued' WHERE status='running'")


def q(sql, args=()):
    return conn().execute(sql, args).fetchall()


def x(sql, args=()):
    c = conn()
    if sql == "BEGIN":
        if c.in_transaction:   # 앞선 요청이 중간에 실패해 트랜잭션이 열린 채 남았으면 정리(안 하면 그 스레드는 계속 500)
            c.execute("ROLLBACK")
        _local.tx = time.time()
        # 그냥 BEGIN 은 읽기부터 시작해 첫 쓰기 때 쓰기 잠금으로 올라가는데, 그 사이 다른 스레드가 한 번이라도 쓰면
        # SQLite 는 기다리지 않고 곧바로 'database is locked' 를 낸다(timeout=30 이 안 먹음).
        # 12/9~ 매일 15:10 전체 다시 넣기(daily_refresh)가 시작 1~13초 만에 이걸로 죽었다 → 처음부터 쓰기 잠금을 잡고(줄 서서 기다림) 시작.
        sql = "BEGIN IMMEDIATE"
    elif c.in_transaction and time.time() - getattr(_local, "tx", time.time()) > 120:
        c.execute("ROLLBACK")   # 2분 넘게 열린 트랜잭션 = 실패하고 남은 것 → 쓰기 잠금을 풀어 다른 작업이 멈추지 않게
    for i in range(4):   # 큰 저장이 30초 넘게 이어지면 'database is locked' → 작업을 버리지 않고 몇 번 더 기다림
        try:
            return c.execute(sql, args)
        except sqlite3.OperationalError as e:
            if i == 3 or c.in_transaction or "locked" not in str(e):
                raise
            time.sleep(1 + i)
