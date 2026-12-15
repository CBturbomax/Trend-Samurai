"""텔레그램 신고가 알림. 봇 토큰은 환경변수 TELEGRAM_BOT_TOKEN(Railway 변수)에만 둠.
받을 채팅은 봇에게 /start를 보내면 자동으로 등록됨(TELEGRAM_CHAT_ID로 직접 지정해도 됨)."""
import json
import os
import time

import requests

from .db import q, x

SITE = "https://trend-samurai-production.up.railway.app"


def _tok():
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() or (_meta("tg_token") or "").strip()   # 사이트 /tg 화면에서 넣은 토큰


def _call(method, **p):
    r = requests.post(f"https://api.telegram.org/bot{_tok()}/{method}", json=p, timeout=30)
    return r.json()


def _meta(k):
    r = q("SELECT value FROM meta WHERE key=?", (k,))
    return r[0]["value"] if r else None


def _put(k, v):
    x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (k, v, time.time()))


def chats():
    """등록된 채팅 + 봇에게 새로 말 건 채팅(/start)."""
    ids = set(json.loads(_meta("tg_chats") or "[]"))
    env = os.environ.get("TELEGRAM_CHAT_ID", "")
    ids |= {int(c) for c in env.split(",") if c.strip().lstrip("-").isdigit()}
    try:
        off = int(_meta("tg_off") or 0)
        for it in _call("getUpdates", offset=off + 1, timeout=0, allowed_updates=["message", "channel_post", "my_chat_member"]).get("result", []):
            off = max(off, it["update_id"])
            mc = it.get("my_chat_member") or {}
            if mc and (mc.get("new_chat_member") or {}).get("status") in ("left", "kicked"):   # 채널·그룹에서 봇을 빼면 등록도 뺌
                ids.discard(mc["chat"]["id"])
                continue
            ok_admin = (mc.get("new_chat_member") or {}).get("status") in ("administrator", "member")
            src = it.get("message") or it.get("channel_post") or (mc if ok_admin else {})
            c = (src.get("chat") or {}).get("id")   # 1:1 대화, 그룹, 채널(봇을 관리자로 넣으면 등록)
            if c and c not in ids:
                ids.add(c)
                _call("sendMessage", chat_id=c, text="트렌드 사무라이 신고가 알림을 이 채팅으로 보내드릴게요.")
        _put("tg_off", str(off))
    except Exception:
        pass
    _put("tg_chats", json.dumps(sorted(ids)))
    return ids


def _when(at):
    y, m = at[:4], int(at[5:7])
    if len(at) == 7 or at.endswith("-01"):
        return f"{m}월"
    return f"{m}/{int(at[8:10])} 주"


def _album(c, pics):
    """pics = [(png, 캡션)] → 10장씩 앨범(첫 장 캡션이 앨범 설명). 채널은 1분 20건 한도라 사이에 3초 쉼."""
    ok = False
    for j in range(0, len(pics), 10):
        part = pics[j:j + 10]
        media = [{"type": "photo", "media": f"attach://p{n}", **({"caption": cap[:1000], "parse_mode": "HTML"} if cap else {})} for n, (_, cap) in enumerate(part)]
        files = {f"p{n}": (f"p{n}.png", png, "image/png") for n, (png, _) in enumerate(part)}
        for _ in range(3):
            r = requests.post(f"https://api.telegram.org/bot{_tok()}/sendMediaGroup",
                              data={"chat_id": c, "media": json.dumps(media, ensure_ascii=False)}, files=files, timeout=120).json()
            if r.get("ok"):
                ok = True
                break
            time.sleep(((r.get("parameters") or {}).get("retry_after") or 5) + 1)
        time.sleep(3)
    return ok


WIN = {"구글 검색": "최근 2년 최고", "유튜브 검색": "최근 2년 최고", "핀터레스트 검색": "최근 2년 최고",
       "틱톡 조회수": "수집 기간 최고", "레딧 글 수": "2023년 이후 최고", "아마존 검색": "수집 기간 최고"}
UNIT = {"구글 검색": "검색 지수", "유튜브 검색": "검색 지수", "핀터레스트 검색": "검색 지수",
        "틱톡 조회수": "조회수", "레딧 글 수": "글", "아마존 검색": "검색량"}


def _n(v):
    v = float(v)
    return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.1f}K" if v >= 1e4 else f"{v:,.0f}"


EMO = {"구글 검색": "🔍", "유튜브 검색": "▶️", "레딧 글 수": "💬", "틱톡 조회수": "🎵", "핀터레스트 검색": "📌", "아마존 검색": "🛒",
       "월마트 글 리뷰": "🏬", "미국 해상 수입": "🚢", "스팀 신작 수": "🎮", "스팀 AI 게임 수": "🎮", "스팀 AI 비중": "🎮",
       "로블록스 신작(월)": "🧱", "로블록스 신규 게임": "🧱", "로블록스 브레이크아웃": "🧱", "로블록스 평균 동접": "🧱"}


def _terms(kid, k):
    """여러 표기를 더해서 잡은 키워드면 그 표기들(띄어쓰기·기호만 다른 건 하나로)."""
    import re
    out, seen = [], set()
    for r in q("SELECT term FROM variants WHERE keyword_id=? ORDER BY rowid", (kid,)):
        n = re.sub(r"[^0-9a-z가-힣ぁ-ヿ一-鿿]", "", r["term"].lower())
        if n not in seen:
            seen.add(n)
            out.append(r["term"])
    return out if len(out) > 1 else [k]


def caption(kid, k, ms, head="", new=None):
    """<신고가 알림> / 키워드(표기들) / 채널 · 시점 — 판단은 차트로."""
    from . import tgchart
    return "\n".join(([head] if head else []) + ["<b>[트렌드 신고가]</b>", "", f"■ <b><u>키워드 : {' / '.join(_terms(kid, k))}</u></b>", "", "■ 신고가 목록", ""]
                     + [f"{EMO.get(m, '🔺')} {m} / {tgchart.when(m, a)}{' 🆕' if new is None or m in new else ''}" for m, a in ms])


def send(items, charts_fn=None, head=""):
    """items = [(kid, 키워드, 지표, 시점)] → 키워드마다 따로: [신고가 차트, 다른 채널 현황] 2장 + 설명 글(캡션). 성공하면 True."""
    ids = chats()
    ids = {c for c in ids if c < 0} or ids   # 채널·그룹(음수 id)이 있으면 그쪽으로만(개인 대화방은 안 보냄)
    if not ids or not items:
        return False
    from . import tgchart
    by = {}
    for kid, k, m, a in items:
        by.setdefault((kid, k), []).append((m, a))
    ok = False
    for (kid, k), ms in by.items():
        pngs, hi, rest = [], [], []
        if charts_fn:
            try:
                hi, rest = charts_fn(kid, {m for m, _ in ms})
                svgs = ([tgchart.svg(k, hi)] if hi else []) + ([tgchart.svg_others(k, rest)] if rest else [])
                pngs = tgchart.render_svgs(svgs) if svgs else []
            except Exception as e:
                print("tg charts:", k, e, flush=True)
        new = {m for m, _ in ms}
        allh = [(h[0], h[1]) for h in hi] or ms   # 그 키워드에서 지금 신고가인 채널 전부(새로 뜬 것엔 🆕)
        cap = caption(kid, k, allh, head, new)
        for c in ids:
            try:
                if pngs:
                    ok |= _album(c, [(p, cap if n == 0 else "") for n, p in enumerate(pngs)])
                else:
                    ok |= bool(_call("sendMessage", chat_id=c, text=cap, parse_mode="HTML", disable_web_page_preview=True).get("ok"))
            except Exception as e:
                print("tg send:", k, e, flush=True)
    return ok


def notify(items, charts_fn=None):
    """items = [(kid, 키워드, 지표, 시점)]. 처음 보는 신고가만 보냄. 처음 켤 땐 지금 것들을 '본 것'으로만 표시(폭탄 방지)."""
    if not _tok():
        return 0
    cur = {f"{k}|{m}|{a}" for _, k, m, a in items}
    raw = _meta("tg_seen")
    if raw is None:
        _put("tg_seen", json.dumps(sorted(cur), ensure_ascii=False))
        return 0
    seen = set(json.loads(raw))
    new = sorted((i for i in items if f"{i[1]}|{i[2]}|{i[3]}" not in seen), key=lambda i: (i[1], i[2]))
    if not new:
        return 0
    if send(new, charts_fn):
        _put("tg_seen", json.dumps(sorted(seen | cur), ensure_ascii=False))
        return len(new)
    return 0
