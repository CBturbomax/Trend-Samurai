"""arctic-shift (제3자 레딧 아카이브) 호출. 다른 소스로 바꾸려면 이 파일만 교체."""
import collections
import datetime as dt

import time

import requests

from ..config import ARCTIC_BASE, START_DATE

SOURCE_NAME = "arctic-shift"


class SlowDown(Exception):
    """422 시간 초과 / 429 / 연결 오류. wait = 서버가 알려준 대기 시간(초) 또는 None."""

    def __init__(self, msg, wait=None):
        super().__init__(msg)
        self.wait = wait


class ServerDown(SlowDown):
    """5xx·연결 오류: 요청이 무거워서가 아니라 서버 쪽 고장일 수 있음. 모든 요청이 이러면 worker 가 장애로 봄."""


class Outage(Exception):
    """서버 장애 중이라 보내지 않음. SlowDown 이 아니어서 작업의 실패로 세지 않는다."""


class BadRequest(Exception):
    """다시 시도해도 소용없는 오류(400, 없는 서브레딧 등)."""


_s = requests.Session()
_s.headers["User-Agent"] = "keyword-tracker (personal research)"


def _get(path, params, timeout=60):
    try:
        r = _s.get(ARCTIC_BASE + path, params=params, timeout=(10, timeout))
    except requests.RequestException as e:
        raise ServerDown(f"연결 오류: {type(e).__name__}")
    if r.status_code == 200:
        try:
            return r.json().get("data") or []
        except ValueError:   # 200 인데 점검 안내 화면 같은 것을 줌
            raise ServerDown("응답이 자료가 아님")
    if r.status_code == 429:
        wait = r.headers.get("X-RateLimit-Reset")
        try:
            w = float(wait) if wait else None
        except ValueError:
            w = None
        if w and w > 1e9:   # 시각(epoch)으로 온 경우 → 남은 초로
            w = w - time.time()
        raise SlowDown("429 요청 제한", min(max(w, 5), 300) if w else None)   # 아무리 길어도 5분(전엔 상한이 없어 멈출 수 있었음)
    if r.status_code == 400:
        raise BadRequest(r.text[:200])
    raise (ServerDown if r.status_code >= 500 else SlowDown)(f"HTTP {r.status_code}")


def monthly_totals(sub, what):
    """what = posts | comments. → {'2024-01': 49, ...} (서브레딧 생기기 전 달은 없음)"""
    data = _get("/api/time_series", {
        "key": f"r/{sub}/{what}/count", "precision": "month", "after": START_DATE})
    out = {}
    for d in data:
        m = dt.datetime.fromtimestamp(d["date"], dt.timezone.utc).strftime("%Y-%m")
        out[m] = int(d["value"])
    return out


def list_times(sub, what, after, before):
    """검색어 없이 그 기간 글/댓글의 created_utc 목록(최대 100개, 오래된 순). 월별 통계가 없는 작은 커뮤니티를 직접 셀 때."""
    path = "/api/posts/search" if what == "posts" else "/api/comments/search"
    return [d["created_utc"] for d in _get(path, {
        "subreddit": sub, "after": int(after), "before": int(before),
        "limit": 100, "sort": "asc", "fields": "created_utc"}, 90)]


def search_posts(sub, term, after, before, field="title"):
    """제목에 term이 든 글의 created_utc 목록(최대 100개, 오래된 순)."""
    data = _get("/api/posts/search", {
        "subreddit": sub, field: term, "after": after, "before": before,
        "limit": 100, "sort": "asc", "fields": "created_utc"})
    return [d["created_utc"] for d in data]


def list_posts(sub, after, before):
    """검색 없이 그 기간 글 목록(최대 100개, 오래된 순). 검색이 막힌 커뮤니티는 이걸로 통째로 받아 직접 셈."""
    return _get("/api/posts/search", {
        "subreddit": sub, "after": after, "before": before,
        "limit": 100, "sort": "asc", "fields": "id,created_utc,title,selftext"}, 90)


BOTS = {"automoderator"}


def search_comments(sub, term, after, before):
    """본문에 term이 든 댓글의 created_utc 목록(최대 100개, 오래된 순). 글 검색보다 무거워 달 단위로 씀.
    봇 댓글(예: '메디큐브 언급 글은 삭제됨' 자동 안내)은 소수 시각(float)으로 돌려줌 → 이어 받기엔 쓰고 셀 때는 뺌."""
    after = int(after) if isinstance(after, float) else after
    data = _get("/api/comments/search", {
        "subreddit": sub, "body": term, "after": after, "before": before,
        "limit": 100, "sort": "asc", "fields": "created_utc,author"})
    return [d["created_utc"] + 0.25 if (d.get("author") or "").lower() in BOTS or (d.get("author") or "").lower().endswith("bot")
            else d["created_utc"] for d in data]


def find_subreddits(prefix):
    data = _get("/api/subreddits/search", {
        "subreddit_prefix": prefix, "limit": 10,
        "fields": "display_name,created_utc,subscribers"})
    return [{"name": d["display_name"], "subscribers": d.get("subscribers") or 0,
             "created_utc": d.get("created_utc")} for d in data]


def top_authors(sub, n=8):
    """최근 글 100개 기준, 글을 많이 쓴 사람."""
    data = _get("/api/posts/search", {
        "subreddit": sub, "limit": 100, "sort": "desc", "fields": "author"})
    c = collections.Counter(d["author"] for d in data
                            if d.get("author") not in (None, "[deleted]", "AutoModerator"))
    return [a for a, _ in c.most_common(n)]


def keyword_authors(sub, term, after, n=6):
    """그 서브레딧에서 제목에 키워드를 쓴 사람들(최근 글 100개 기준, 많이 쓴 순)."""
    data = _get("/api/posts/search", {
        "subreddit": sub, "title": term, "after": after, "limit": 100, "sort": "desc", "fields": "author"})
    c = collections.Counter(d["author"] for d in data
                            if d.get("author") not in (None, "[deleted]", "AutoModerator"))
    return [a for a, _ in c.most_common(n)]


def author_subreddits(author, n=20):
    data = _get("/api/users/interactions/subreddits", {
        "author": author, "limit": n, "after": "1year"})
    return [(d["subreddit"], d["count"]) for d in data]
