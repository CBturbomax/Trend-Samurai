"""더우인(중국 틱톡) 공개 페이지 진단·수집 — 로그인 없이 보이는 것만.

- probe(url): 더우인 계열 공개 페이지를 실제 브라우저로 열어, 페이지가 스스로 받는 JSON 응답(주소·앞부분)과 화면 글자를 남김.
  서명(a_bogus 등)은 페이지가 직접 붙이므로 흉내 내지 않는다. 사람 확인(캡차)이 뜨면 거기서 멈추고 그대로 보고한다.
- get(url): 같은 주소를 서버에서 그냥 한 번 받아 봄(서명 없이 열리는 공개 주소인지 확인용).
허용 주소는 더우인 계열만.
"""
import json
import os
import urllib.parse
import urllib.request

from .tiktok import UA, drop_cache

HOSTS = ("douyin.com", "iesdouyin.com", "oceanengine.com", "snssdk.com", "amemv.com", "douyinstatic.com")
SHOT = "/data/douyin_probe.png"
MUA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 "
       "(KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1")


def allowed(url):
    h = (urllib.parse.urlsplit(url).hostname or "").lower()
    return url.startswith("https://") and any(h == d or h.endswith("." + d) for d in HOSTS)


def get(url, mobile=False, find=""):
    if not allowed(url):
        return {"error": "더우인 계열 주소만"}
    url = urllib.parse.quote(url, safe=":/?&=%#+,;@")
    req = urllib.request.Request(url, headers={"User-Agent": MUA if mobile else UA, "Referer": "https://www.douyin.com/",
                                               "Accept-Language": "zh-CN,zh;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            b = r.read(3000000)
            t = b.decode("utf-8", "replace")
            if "%22" in t and "RENDER_DATA" in t:   # 페이지에 박힌 자료가 주소 인코딩돼 있음
                t = urllib.parse.unquote(t)
            out = {"status": r.status, "final": r.geturl()[:200], "len": len(b), "body": t[:1500]}
            if find:
                hits, i = [], t.find(find)
                while i >= 0 and len(hits) < 12:
                    hits.append(t[max(0, i - 300):i + 500])
                    i = t.find(find, i + 1)
                out["hits"] = hits
            return out
    except urllib.error.HTTPError as e:
        return {"status": e.code, "body": e.read(600).decode("utf-8", "replace")}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


def probe(url, wait=12, mobile=False, keep=""):
    """keep: 이 글자가 들어간 응답 주소는 본문을 길게(6000자) 남김."""
    if not allowed(url):
        return {"error": "더우인 계열 주소만"}
    from playwright.sync_api import sync_playwright
    seen, out = [], {}

    def on_resp(resp):
        try:
            u = resp.url
            ct = (resp.headers or {}).get("content-type", "")
            if "json" not in ct and "/aweme/" not in u and "/api/" not in u:
                return
            if not any(d in u for d in HOSTS):
                return
            n = 6000 if keep and keep in u else 400
            seen.append({"url": u.split("?")[0][-90:], "status": resp.status, "body": resp.text()[:n]})
        except Exception as ex:
            seen.append({"url": resp.url[-90:], "err": str(ex)[:80]})

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("KT_CHROMIUM") or None,
                                    args=["--no-sandbox", "--disable-dev-shm-usage"])
        kw = dict(user_agent=MUA if mobile else UA, locale="zh-CN", viewport={"width": 390, "height": 844} if mobile else {"width": 1280, "height": 900})
        ctx = browser.new_context(**kw)
        ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
        page = ctx.new_page()
        page.on("response", on_resp)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            out["goto_err"] = f"{type(e).__name__}: {str(e)[:150]}"
        page.wait_for_timeout(int(wait * 1000))
        out["final_url"] = page.url[:200]
        out["title"] = page.title()
        try:
            out["text"] = page.inner_text("body")[:1500]
        except Exception:
            pass
        try:
            page.screenshot(path=SHOT)
        except Exception:
            pass
        browser.close()
    drop_cache()
    out["responses"] = seen[:40]
    return out


# ───── 로그인 없이 받는 더우인 '화제(#해시태그)' 누적 조회수 ─────
# iesdouyin 공유 페이지가 쓰는 공개 주소: 서명·로그인 없이 열림(2026-12-21 확인, 미국 서버에서도 됨).
#   화제 정보: /web/api/v2/challenge/info/?ch_id=… → ch_info.view_count(그 화제가 붙은 영상들의 누적 조회수)
#   영상 공유 페이지: /share/video/{id}/ → text_extra 안에 화제 이름·번호
# 누적값이라 매일 적어 두고 '하루 증가분'을 관심도로 쓴다(과거치는 없음, 기록 시작일부터).
import re

_TAG_RE = re.compile(r'"hashtag_name":"([^"]+)","hashtag_id":"?(\d+)')


def _text(url):
    req = urllib.request.Request(urllib.parse.quote(url, safe=":/?&=%#+,;@"),
                                 headers={"User-Agent": MUA, "Referer": "https://www.iesdouyin.com/", "Accept-Language": "zh-CN,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=25) as r:
        t = r.read(4000000).decode("utf-8", "replace")
    if "%22" in t and "RENDER_DATA" in t:
        t = urllib.parse.unquote(t)
    return t


def video_tags(vid):
    """영상 하나에 붙은 화제 → [(이름, 번호)]"""
    t = _text(f"https://www.iesdouyin.com/share/video/{int(vid)}/")
    out = []
    for name, cid in _TAG_RE.findall(t.replace('\\"', '"')):
        if (name, cid) not in out:
            out.append((name, cid))
    return out


def tag_info(cid):
    """화제 번호 → {'name', 'views'}. 없는 화제면 None."""
    d = json.loads(_text(f"https://www.iesdouyin.com/web/api/v2/challenge/info/?ch_id={int(cid)}"))
    ci = d.get("ch_info") or {}
    if d.get("status_code") != 0 or not ci.get("cha_name"):
        return None
    return {"name": ci["cha_name"], "views": int(ci.get("view_count") or 0)}


# ───── 巨量算数(抖音 검색지수) 과거치 — 로그인 쿠키(DOUYIN_COOKIE)로 ─────
# 페이지(trendinsight.oceanengine.com/arithmetic-index)를 실제 브라우저로 연 뒤, 그 페이지 안에서
# get_multi_keyword_hot_trend 를 XHR 로 부른다 → 서명은 페이지 스크립트가 직접 붙임(흉내 안 냄).
# 응답 data 는 base64 + AES-128-CFB(공개 구현 RSSHub 와 같은 키). 쿠키는 Railway 변수에만, 화면·로그에 안 남김.
TI_PAGE = "https://trendinsight.oceanengine.com/arithmetic-index"
TI_API = "https://trendinsight.oceanengine.com/api/open/index/get_multi_keyword_hot_trend"
_K, _IV = b"anN2bXA2NjYsamlh", b"amlheW91LHFpYW53"


def _decrypt(b64):
    import base64
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    d = Cipher(algorithms.AES(_K), modes.CFB(_IV)).decryptor()
    return json.loads((d.update(base64.b64decode(b64)) + d.finalize()).decode("utf-8"))


def _cookies():
    raw = os.environ.get("DOUYIN_COOKIE", "").strip()
    out = []
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            for dom in (".oceanengine.com", ".douyin.com"):
                out.append({"name": k.strip(), "value": v.strip(), "domain": dom, "path": "/"})
    return out


def has_cookie():
    return bool(os.environ.get("DOUYIN_COOKIE", "").strip())


def hot_trend(batches, start, end, app="aweme", wait=8):
    """batches: [[키워드 최대 5개], …] · start/end 'YYYYMMDD'. 브라우저 한 번 열고 묶음마다 부름.
    돌려주는 값: {"page": 최종 주소, "results": [{"kw":[…], "status":…, "data":해독값 또는 None, "err":…}]}"""
    from playwright.sync_api import sync_playwright
    out = {"results": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("KT_CHROMIUM") or None,
                                    args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = browser.new_context(user_agent=UA, locale="zh-CN", viewport={"width": 1280, "height": 900})
        ck = _cookies()
        if ck:
            ctx.add_cookies(ck)
        ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font", "stylesheet") else r.continue_())
        page = ctx.new_page()
        try:
            page.goto(TI_PAGE, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            out["goto_err"] = f"{type(e).__name__}: {str(e)[:150]}"
        page.wait_for_timeout(int(wait * 1000))
        out["page"] = page.url[:160]
        for kws in batches:
            body = json.dumps({"keyword_list": kws, "start_date": start, "end_date": end, "app_name": app}, ensure_ascii=False)
            try:
                r = page.evaluate("""([u, b]) => new Promise(res => {
                    const x = new XMLHttpRequest(); x.open('POST', u, true);
                    x.setRequestHeader('accept', 'application/json, text/plain, */*');
                    x.setRequestHeader('content-type', 'application/json;charset=UTF-8');
                    x.timeout = 30000;
                    x.onload = () => res({status: x.status, text: x.responseText});
                    x.onerror = () => res({status: -1, text: ''});
                    x.ontimeout = () => res({status: -2, text: ''});
                    x.send(b); })""", [TI_API, body])
            except Exception as e:
                out["results"].append({"kw": kws, "err": f"{type(e).__name__}: {str(e)[:120]}"})
                continue
            item = {"kw": kws, "status": r.get("status")}
            try:
                j = json.loads(r.get("text") or "{}")
                item["code"] = j.get("status", j.get("code"))
                item["msg"] = (j.get("msg") or j.get("message") or "")[:120]
                if isinstance(j.get("data"), str) and j["data"]:
                    item["data"] = _decrypt(j["data"])
                else:
                    item["raw"] = (r.get("text") or "")[:300]
            except Exception as e:
                item["err"] = f"{type(e).__name__}: {str(e)[:120]}"
                item["raw"] = (r.get("text") or "")[:300]
            out["results"].append(item)
            page.wait_for_timeout(4000)
        browser.close()
    drop_cache()
    return out


def jsgrep(url, pat, ctx=150, limit=40):
    """공개 스크립트 파일에서 글자 찾기(API 주소·필드 이름 파악용)."""
    import re as _re
    if not allowed(url):
        return {"error": "더우인 계열 주소만"}
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=40) as r:
        t = r.read(20000000).decode("utf-8", "replace")
    hits = [t[max(0, m.start() - ctx):m.end() + ctx] for m in _re.finditer(pat, t)][:limit]
    return {"len": len(t), "n": len(hits), "hits": hits}
