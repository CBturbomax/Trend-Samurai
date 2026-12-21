"""바이두 지수(百度指数, index.baidu.com) — 중국 검색 지수. 키 대신 '로그인 쿠키'가 있어야 한다.

- 바이두 지수는 로그인한 사람에게만 숫자를 준다. 그래서 사용자가 자기 바이두 계정으로 로그인한 뒤
  쿠키 BDUSS 값을 Railway 변수 BAIDU_COOKIE 에 넣어 두면, 서버가 그 쿠키로 받아 온다.
  (값만 넣어도 되고 'BDUSS=…; 다른쿠키=…' 처럼 통째로 넣어도 된다.)
- 숫자 요청(SearchApi/index)에는 페이지 자바스크립트가 만드는 'Cipher-Text' 머리글이 붙는다. 이걸 직접 흉내 내지 않고
  실제 브라우저(Chromium)로 지수 페이지를 열어 페이지가 스스로 보내는 요청의 기간만 바꿔 끼운다(머리글은 페이지가 붙임).
- 응답 숫자는 암호화돼 온다. 같은 응답의 uniqid 로 열쇠(/Interface/ptbk)를 받아 글자 치환으로 푼다.
- 기간이 365일을 넘으면 바이두가 '주간'(그 주 하루 평균)으로 준다. 2011-01-01 부터가 PC+모바일 합계(all).
"""
import datetime as dt
import json
import os
import urllib.parse

from .tiktok import UA, drop_cache

SOURCE_NAME = "바이두 지수 index.baidu.com (로그인 쿠키)"
START = dt.date(2011, 1, 3)   # PC+모바일 합계가 있는 첫 월요일(2011-01-01 이후)


class BaiduError(Exception):
    pass


class BaiduAuthError(BaiduError):
    """쿠키가 없거나 로그인이 풀림 — 사용자가 쿠키를 새로 넣어야 함."""


class BaiduBlocked(BaiduError):
    """바이두가 이 서버의 조회를 막음(status 10001 등) — 몇 시간 쉬어야 함. 더 두드리면 더 오래 막힘."""


class BaiduNoWord(BaiduError):
    """바이두 지수에 아직 수록되지 않은 검색어."""


def cookie_pairs():
    raw = (os.environ.get("BAIDU_COOKIE") or "").strip()
    if not raw:
        return []
    if "=" not in raw:   # 값만 넣은 경우
        return [("BDUSS", raw)]
    out = []
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() and v.strip():
                out.append((k.strip(), v.strip()))
    return out


def has_cookie():
    return any(k == "BDUSS" for k, _ in cookie_pairs())


def decrypt(key, data):
    """ptbk 열쇠: 앞 절반 글자 → 뒤 절반 글자로 바꿈."""
    n = len(key) // 2
    m = dict(zip(key[:n], key[n:]))
    return "".join(m.get(c, c) for c in data)


def last_sunday(today=None):
    """다 찬 마지막 주의 일요일(바이두는 하루 늦게 올라오므로 그저께 기준)."""
    d = (today or dt.date.today()) - dt.timedelta(days=2)
    return d - dt.timedelta(days=(d.weekday() + 1) % 7)


def _ranges(start, end):
    """요청 기간: 먼저 한 번에, 안 되면 2년씩(365일 넘으면 주간으로 옴)."""
    yield [(start, end)]
    out, s = [], start
    while s <= end:
        e = min(s + dt.timedelta(days=7 * 104 - 1), end)
        if (e - s).days < 366 and out:   # 마지막 조각이 1년 안쪽이면 앞 조각에 붙임(일간으로 오지 않게)
            out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
        s = e + dt.timedelta(days=1)
    yield out


def _points(ui, key):
    """userIndexes 한 줄 → {월요일 날짜: 값}. 주간이면 그대로, 일간이면 주(월~일) 평균."""
    a = ui.get("all") or {}
    raw = a.get("data") or ""
    vals = decrypt(key, raw).split(",") if raw else []
    s = dt.date.fromisoformat(a.get("startDate"))
    e = dt.date.fromisoformat(a.get("endDate"))
    days = (e - s).days + 1
    step = 7 if days > 366 or ui.get("type") == "week" else 1
    if step == 1 and len(vals) != days and len(vals) * 7 >= days - 6:
        step = 7
    out, acc = {}, {}
    for i, v in enumerate(vals):
        if v == "":
            continue
        d = s + dt.timedelta(days=i * step)
        if step == 7:
            out[d.isoformat()] = float(v)
        else:
            wk = d - dt.timedelta(days=d.weekday())
            acc.setdefault(wk.isoformat(), []).append(float(v))
    for wk, xs in acc.items():
        if len(xs) == 7:   # 덜 찬 주는 버림
            out[wk] = round(sum(xs) / 7, 1)
    return out


def weekly(word, start=None, end=None):
    """검색어 하나 → {주 시작 월요일 'YYYY-MM-DD': 그 주 하루 평균 지수}. 2011년부터 지난 일요일까지."""
    pairs = cookie_pairs()
    if not any(k == "BDUSS" for k, _ in pairs):
        raise BaiduAuthError("BAIDU_COOKIE(BDUSS) 없음")
    start = start or START
    end = end or last_sunday()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise BaiduError("브라우저(playwright)가 설치되지 않음")
    target = {"q": None, "body": None, "err": None}

    def rewrite(route):
        if target["q"] and "/api/SearchApi/index" in route.request.url:
            q_ = target["q"]
            target["q"] = None   # 한 번만 바꿔 끼움
            try:   # 페이지가 붙인 머리글(Cipher-Text 등) 그대로, 기간만 바꿔서 직접 받아 둠(페이지가 넘어가도 본문을 잃지 않게)
                resp = route.fetch(url="https://index.baidu.com/api/SearchApi/index?" + q_)
                target["body"] = resp.json()
                route.fulfill(response=resp)
            except Exception as ex:
                target["err"] = f"{type(ex).__name__}: {str(ex)[:120]}"
                try:
                    route.continue_()
                except Exception:
                    pass
        elif route.request.resource_type in ("image", "media", "font"):
            route.abort()
        else:
            route.continue_()

    wj = json.dumps([[{"name": word, "wordType": 1}]], ensure_ascii=False, separators=(",", ":"))
    page_url = ("https://index.baidu.com/v2/main/index.html#/trend/" + urllib.parse.quote(word)
                + "?words=" + urllib.parse.quote(word))
    last_err = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("KT_CHROMIUM") or None,
                                        args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx = browser.new_context(user_agent=UA, locale="zh-CN", viewport={"width": 1280, "height": 900})
            ctx.add_cookies([{"name": k, "value": v, "domain": ".baidu.com", "path": "/"} for k, v in pairs])
            ctx.route("**/*", rewrite)
            page = ctx.new_page()
            first = True
            for plan in _ranges(start, end):
                pts, ok = {}, True
                for s, e in plan:
                    target.update(q=urllib.parse.urlencode({"area": 0, "word": wj, "startDate": s.isoformat(),
                                                            "endDate": e.isoformat()}), body=None, err=None)
                    try:
                        if first:
                            page.goto(page_url, wait_until="domcontentloaded", timeout=45000)
                            first = False
                        else:
                            page.reload(wait_until="domcontentloaded", timeout=45000)
                    except Exception:
                        pass
                    for _ in range(90):   # 최대 45초
                        if target["body"] is not None or target["err"]:
                            break
                        page.wait_for_timeout(500)
                    body = target["body"]
                    if body is None:
                        if "passport.baidu.com" in (page.url or ""):
                            raise BaiduAuthError("로그인 페이지로 넘어감(쿠키 만료)")
                        raise BaiduError(f"지수 응답을 못 받음: {target['err'] or '페이지가 지수를 부르지 않음'} · 페이지 {page.url[:80]}")
                    st = body.get("status")
                    if st == 10000 or "login" in str(body.get("message", "")).lower():
                        raise BaiduAuthError(f"로그인 풀림(status {st})")
                    if st == 10001:
                        raise BaiduBlocked("바이두가 조회를 막음(status 10001)")
                    data = body.get("data") or {}
                    uis = data.get("userIndexes") or [] if isinstance(data, dict) else []
                    if st != 0 or not uis:
                        if st == 0 and not uis:
                            raise BaiduNoWord(f"수록 안 된 검색어(status {st})")
                        last_err = f"status {st} {str(body.get('message'))[:80]}"
                        ok = False
                        break
                    kr = ctx.request.get("https://index.baidu.com/Interface/ptbk?uniqid=" + str(data.get("uniqid")),
                                         headers={"Referer": "https://index.baidu.com/v2/index.html"})
                    key = (kr.json() or {}).get("data")
                    if not key:
                        last_err = "ptbk 열쇠 없음"
                        ok = False
                        break
                    pts.update(_points(uis[0], key))
                if ok and pts:
                    browser.close()
                    return dict(sorted(pts.items()))
            browser.close()
    except BaiduError:
        raise
    except Exception as e:
        raise BaiduError(f"브라우저 실행 실패: {type(e).__name__}: {str(e)[:100]}")
    finally:
        drop_cache()
    raise BaiduError(last_err or "숫자를 못 받음")


SHOT = "/tmp/baidu_probe.png"


def probe(word="布鲁可", rewrite=False):
    """진단용: 지수 페이지를 열어 바이두 쪽 요청(주소·조건·머리글 이름·응답 앞부분)과 화면을 남김.
    rewrite=True 면 지수 요청 조건을 이 검색어·최근 1년으로 바꿔 끼워 봄. 쿠키 값은 내보내지 않음."""
    from playwright.sync_api import sync_playwright
    pairs = cookie_pairs()
    seen, out = [], {"cookie_names": [k for k, _ in pairs]}
    wj = json.dumps([[{"name": word, "wordType": 1}]], ensure_ascii=False, separators=(",", ":"))
    e_ = last_sunday()
    q_new = urllib.parse.urlencode({"area": 0, "word": wj, "startDate": (e_ - dt.timedelta(days=364)).isoformat(),
                                    "endDate": e_.isoformat()})

    def handler(route):
        r = route.request
        u = r.url
        if "index.baidu.com" in u and ("/api/" in u or "/Interface/" in u):
            nu = u
            if rewrite and "/api/SearchApi/index" in u:
                nu = "https://index.baidu.com/api/SearchApi/index?" + q_new
            try:
                resp = route.fetch(url=nu)
                body = resp.text()[:300]
                seen.append({"url": u.split("?")[0][-60:], "query": urllib.parse.unquote(nu.split("?", 1)[1])[:200] if "?" in nu else "",
                             "headers": sorted(k for k in r.headers if k.lower() not in ("cookie",)),
                             "status": resp.status, "body": body})
                route.fulfill(response=resp)
                return
            except Exception as ex:
                seen.append({"url": u.split("?")[0][-60:], "err": f"{type(ex).__name__}: {str(ex)[:100]}"})
        if r.resource_type in ("image", "media", "font"):
            route.abort()
        else:
            route.continue_()
    page_url = ("https://index.baidu.com/v2/main/index.html#/trend/" + urllib.parse.quote(word)
                + "?words=" + urllib.parse.quote(word))
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("KT_CHROMIUM") or None,
                                    args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = browser.new_context(user_agent=UA, locale="zh-CN", viewport={"width": 1280, "height": 900})
        ctx.add_cookies([{"name": k, "value": v, "domain": ".baidu.com", "path": "/"} for k, v in pairs])
        ctx.route("**/*", handler)
        page = ctx.new_page()
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            out["goto_err"] = f"{type(e).__name__}: {str(e)[:150]}"
        page.wait_for_timeout(15000)
        out["final_url"] = page.url[:150]
        out["title"] = page.title()
        try:
            out["text"] = page.inner_text("body")[:400]
        except Exception:
            pass
        try:
            page.screenshot(path=SHOT)
        except Exception:
            pass
        browser.close()
    drop_cache()
    out["responses"] = seen[:30]
    return out
