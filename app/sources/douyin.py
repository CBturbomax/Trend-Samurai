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

HOSTS = ("douyin.com", "iesdouyin.com", "oceanengine.com", "snssdk.com", "amemv.com")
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
