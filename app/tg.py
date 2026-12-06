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
    """pics = [(png, 캡션)] → 10장씩 앨범. 채널은 1분 20건 한도라 사이에 3초 쉼."""
    for j in range(0, len(pics), 10):
        part = pics[j:j + 10]
        media = [{"type": "photo", "media": f"attach://p{n}", "caption": cap[:1000]} for n, (_, cap) in enumerate(part)]
        files = {f"p{n}": (f"p{n}.png", png, "image/png") for n, (png, _) in enumerate(part)}
        for _ in range(3):
            r = requests.post(f"https://api.telegram.org/bot{_tok()}/sendMediaGroup",
                              data={"chat_id": c, "media": json.dumps(media, ensure_ascii=False)}, files=files, timeout=120).json()
            if r.get("ok"):
                break
            time.sleep(((r.get("parameters") or {}).get("retry_after") or 5) + 1)
        time.sleep(3)


def send(items, charts_fn=None, head="🔺 신고가"):
    """items = [(kid, 키워드, 지표, 시점)] → 목록 글 1개 + 키워드마다 차트 그림(앨범). 성공하면 True."""
    ids = chats()
    ids = {c for c in ids if c < 0} or ids   # 채널·그룹(음수 id)이 있으면 그쪽으로만(개인 대화방은 안 보냄)
    if not ids or not items:
        return False
    by = {}
    for kid, k, m, a in items:
        by.setdefault((kid, k), []).append((m, a))
    lines = [f"{head} {len(items)}건 · 키워드 {len(by)}개"] + [
        f"• {k} — " + ", ".join(f"{m}({_when(a)})" for m, a in ms) for (_, k), ms in by.items()] + [SITE]
    ok = False
    for c in ids:
        try:
            ok |= bool(_call("sendMessage", chat_id=c, text="\n".join(lines), disable_web_page_preview=True).get("ok"))
        except Exception:
            pass
    if ok and charts_fn:
        try:
            from . import tgchart
            todo = [(k, charts_fn(kid, {m for m, _ in ms})) for (kid, k), ms in by.items()]
            todo = [(k, it) for k, it in todo if it]
            pngs = tgchart.render(todo)
            pics = [(png, f"{k} · " + ", ".join(m for m, _, _ in it)) for png, (k, it) in zip(pngs, todo)]
            for c in ids:
                _album(c, pics)
        except Exception as e:
            print("tg charts:", e, flush=True)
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
