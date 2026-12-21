"""抖音指数(옛 巨量算数) 과거치 — 사용자가 직접 가입·로그인한 더우인 계정의 쿠키로 받는다.

- 쿠키: Railway 변수 DOUYIN_COOKIE (creator.douyin.com 에서 복사한 Cookie 줄 통째). 화면·로그·응답에 값을 남기지 않음.
- 로그인 확인: creator.douyin.com/web/api/media/user/info/ 가 status_code 0 이면 로그인 상태.
- 로그인이 풀리면 텔레그램으로 한 번 알림(다시 붙으면 알림 다시 켜짐). 이미 받은 값은 지우지 않음.
- 실제 수집은 페이지를 실제 브라우저로 열고 페이지가 스스로 부르는 응답을 받는다(서명 흉내 안 냄).
  받은 주간 값은 trends_w(gprop=douyin, geo=CN) — DataXAPI 로 받은 것과 같은 자리·같은 뜻(하루 평균 검색 지수).
"""
import json
import os
import threading
import time

import requests

from .db import q, x

PAGE = "https://creator.douyin.com/creator-micro/creator-count/"
INFO = "https://creator.douyin.com/web/api/media/user/info/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
DUMP = "/data/dyidx_probe.json"
SHOT = "/data/dyidx_probe.png"
LOCK = threading.Lock()


def _raw():
    return os.environ.get("DOUYIN_COOKIE", "").strip()


def _set(k, v):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, v, time.time()))


def _meta(k):
    r = q("SELECT value FROM meta WHERE key=?", (k,))
    return r[0]["value"] if r else None


def cookies():
    out = []
    for part in _raw().split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k.strip():
                out.append({"name": k.strip(), "value": v.strip(), "domain": ".douyin.com", "path": "/"})
    return out


def login_ok():
    """(로그인 여부, 설명). 쿠키 값은 돌려주지 않음."""
    if not _raw():
        return False, "쿠키 없음 — Railway 변수 DOUYIN_COOKIE 가 비어 있음"
    try:
        r = requests.get(INFO, headers={"User-Agent": UA, "Cookie": _raw(), "Referer": PAGE}, timeout=25)
        j = r.json()
        sc = j.get("status_code")
        if sc == 0:
            return True, "로그인 됨"
        return False, f"로그인 안 됨({sc} {j.get('status_msg', '')})"
    except Exception as e:
        return None, f"확인 실패: {type(e).__name__}"


def state():
    ok, msg = login_ok()
    _set("dyidx:state", json.dumps({"ok": ok, "msg": msg, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, ensure_ascii=False))
    if ok is False and _raw():
        alert()
    elif ok:
        x("DELETE FROM meta WHERE key='dyidx:alerted'")
    return {"cookie": bool(_raw()), "ok": ok, "msg": msg}


def alert():
    if _meta("dyidx:alerted"):
        return
    _set("dyidx:alerted", "1")
    try:
        from . import tg
        for c in tg.chats():
            tg._call("sendMessage", chat_id=c, text="트렌드 사무라이: 더우인 로그인이 풀렸어요. creator.douyin.com 에 다시 로그인해서 "
                                                   "Cookie 줄을 Railway 변수 DOUYIN_COOKIE 에 새로 넣어 주세요. 이미 받은 값은 그대로 있어요.")
    except Exception as e:
        print("dyidx alert 실패", e, flush=True)


# 페이지가 받는 응답 중 지수·추이로 보이는 것만 길게 남김
_KEEP = ("index", "trend", "keyword", "hot", "search", "count")
_HOOK = """
(() => { const P = JSON.parse; window.__caps = [];
  JSON.parse = function(t, r) { const o = P.call(this, t, r);
    try { if (typeof t === 'string' && t.length > 300 && /index|trend|hot_list|search/i.test(t.slice(0, 4000)))
            window.__caps.push(t.slice(0, 20000)); } catch (e) {}
    return o; }; })();
"""


def discover(kw="布鲁可", wait=10):
    """로그인 쿠키로 抖音指数 화면을 열고 검색창에 kw 를 넣어, 페이지가 부르는 응답을 모음(주소·본문 앞부분).
    전체는 /data/dyidx_probe.json, 화면은 /data/dyidx_probe.png. 사람 확인이 뜨면 거기서 멈추고 그대로 보고."""
    from playwright.sync_api import sync_playwright
    if not _raw():
        return {"error": "쿠키 없음"}
    seen, out = [], {}

    def on_resp(resp):
        try:
            u = resp.url
            if "douyin.com" not in u and "oceanengine" not in u:
                return
            ct = (resp.headers or {}).get("content-type", "")
            if "json" not in ct:
                return
            body = resp.text()
            long_ = any(k in u.lower() for k in _KEEP)
            seen.append({"url": u.split("?")[0], "q": u.split("?")[1][:300] if "?" in u else "", "status": resp.status,
                         "body": body[:20000 if long_ else 300]})
        except Exception as ex:
            seen.append({"url": resp.url[:120], "err": str(ex)[:80]})

    with LOCK, sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("KT_CHROMIUM") or None,
                                    args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = browser.new_context(user_agent=UA, locale="zh-CN", viewport={"width": 1366, "height": 900})
        ctx.add_cookies(cookies())
        ctx.add_init_script(_HOOK)
        ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
        page = ctx.new_page()
        page.on("response", on_resp)
        try:
            page.goto(PAGE, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            out["goto_err"] = f"{type(e).__name__}: {str(e)[:150]}"
        page.wait_for_timeout(wait * 1000)
        out["url1"] = page.url[:160]
        try:   # 검색창(placeholder 에 '搜索' 또는 '关键词')
            box = page.locator("input[placeholder*='搜索'], input[placeholder*='关键词'], input[placeholder*='输入']").first
            box.click(timeout=8000)
            box.fill(kw)
            box.press("Enter")
            out["typed"] = True
        except Exception as e:
            out["typed"] = f"검색창 못 찾음: {type(e).__name__}"
        page.wait_for_timeout(wait * 1000)
        out["url2"] = page.url[:200]
        try:
            out["text"] = page.inner_text("body")[:2500]
        except Exception:
            pass
        try:
            caps = page.evaluate("window.__caps || []")
        except Exception:
            caps = []
        try:
            page.screenshot(path=SHOT, full_page=True)
        except Exception:
            pass
        browser.close()
    try:
        with open(DUMP, "w") as f:
            json.dump({"out": out, "resp": seen, "parsed": caps}, f, ensure_ascii=False)
    except Exception:
        pass
    out["n_resp"] = len(seen)
    out["resp"] = [{"url": s.get("url"), "status": s.get("status"), "len": len(s.get("body") or ""),
                    "head": (s.get("body") or "")[:160]} for s in seen][:60]
    out["parsed"] = [c[:300] for c in caps][:15]
    return out


def _loop():
    time.sleep(150)
    while True:
        try:
            if _raw():
                state()
        except Exception as e:
            print("dyidx loop:", e, flush=True)
        time.sleep(6 * 3600)


def start():
    threading.Thread(target=_loop, daemon=True, name="dyidx").start()
