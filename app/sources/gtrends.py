"""구글 트렌드 비공식 창구(12/29): 예전에 쓰던 pytrends 4.9.2 가 보내던 요청을 그대로 보냄 — 주소·순서·머리말·쿠키·값 모두 같음.

pytrends 는 표 하나 만들자고 pandas 를 통째로 끌고 와 서버 메모리를 40MB 넘게 하루 종일 차지했음(메모리가 레일웨이 요금의 대부분).
여기서는 쓰는 것(기간별 관심도·연관 검색어)만 옮기고 표 대신 목록으로 돌려줌. 요청 간격·횟수는 부르는 쪽(autotune)이 그대로 지킴.
"""
import datetime as dt
import json

import requests

BASE = "https://trends.google.com/trends"


class ResponseError(Exception):
    @classmethod
    def from_response(cls, r):
        e = cls(f"The request failed: Google returned a response with code {r.status_code}")
        e.response = r
        return e


class TooManyRequestsError(ResponseError):
    pass


class TrendReq:
    def __init__(self, hl="en-US", tz=0, timeout=(10, 30)):
        self.hl, self.tz, self.timeout = hl, tz, timeout
        c = requests.get(f"{BASE}/explore/?geo={hl[-2:]}", timeout=timeout, proxies="").cookies
        self.cookies = {k: v for k, v in c.items() if k == "NID"}
        self.words, self.time, self.related = [], {}, []

    def _get(self, url, cut, params, post=False):
        s = requests.session()
        s.headers.update({"accept-language": self.hl})
        r = (s.post if post else s.get)(url, timeout=self.timeout, cookies=self.cookies, params=params)
        t = r.headers["Content-Type"]
        if r.status_code == 200 and "application/json" in t or "application/javascript" in t or "text/javascript" in t:
            return json.loads(r.text[cut:])
        raise (TooManyRequestsError if r.status_code == 429 else ResponseError).from_response(r)

    def build_payload(self, words, timeframe="today 5-y", geo="", gprop=""):
        """무엇을 물을지 정하고, 답을 받아 갈 표(token)를 얻음."""
        if gprop not in ("", "images", "news", "youtube", "froogle"):
            raise ValueError("gprop must be empty (to indicate web), images, news, youtube, or froogle")
        self.words = words
        req = {"comparisonItem": [{"keyword": w, "time": timeframe, "geo": geo} for w in words], "category": 0, "property": gprop}
        ws = self._get(f"{BASE}/api/explore", 4, {"hl": self.hl, "tz": self.tz, "req": json.dumps(req)}, post=True)["widgets"]
        self.time = next((w for w in reversed(ws) if w["id"] == "TIMESERIES"), self.time)
        self.related = [w for w in ws if "RELATED_QUERIES" in w["id"]]

    def interest_over_time(self):
        """→ [(시각(UTC), [검색어 차례대로 값], 진행 중인가)] 오래된 순. 자료가 없으면 []."""
        w = self.time
        rows = self._get(f"{BASE}/api/widgetdata/multiline", 5,
                         {"req": json.dumps(w["request"]), "token": w["token"], "tz": self.tz})["default"]["timelineData"]
        n = len(self.words)
        if rows and len(set(self.words)) < n:
            raise ValueError("같은 검색어가 두 번")
        out = []
        for r in rows:
            v = [int(str(a)) for a in r["value"][:n]]
            if len(v) < n:
                raise KeyError(len(v))
            out.append((dt.datetime.fromtimestamp(float(r["time"]), dt.timezone.utc), v, r.get("isPartial") is True))
        return sorted(out, key=lambda r: r[0])

    def related_queries(self):
        """→ {검색어: 급상승 연관 검색어 [(말, 값)] | None}"""
        out = {}
        for w in self.related:
            try:
                k = w["request"]["restriction"]["complexKeywordsRestriction"]["keyword"][0]["value"]
            except KeyError:
                k = ""
            d = self._get(f"{BASE}/api/widgetdata/relatedsearches", 5, {"req": json.dumps(w["request"]), "token": w["token"], "tz": self.tz})
            try:
                rs = d["default"]["rankedList"][1]["rankedKeyword"]
                out[k] = [(r["query"], r["value"]) for r in rs] or None
            except KeyError:
                out[k] = None
        return out
