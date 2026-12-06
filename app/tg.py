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


def notify(items):
    """items = [(키워드, 지표, 시점)]. 처음 보는 신고가만 보냄. 처음 켤 땐 지금 것들을 '본 것'으로만 표시(폭탄 방지)."""
    if not _tok():
        return 0
    ids = chats()
    ids = {c for c in ids if c < 0} or ids   # 채널·그룹(음수 id)이 있으면 그쪽으로만(개인 대화방은 안 보냄)
    cur = {f"{k}|{m}|{a}" for k, m, a in items}
    raw = _meta("tg_seen")
    if raw is None:
        _put("tg_seen", json.dumps(sorted(cur), ensure_ascii=False))
        return 0
    seen = set(json.loads(raw))
    new = sorted(i for i in items if f"{i[0]}|{i[1]}|{i[2]}" not in seen)
    if not new:
        return 0
    if not ids:
        return 0   # 받을 채팅이 아직 없으면 '본 것'으로 표시하지 않고 다음에 보냄
    lines = [f"🔺 신고가 {len(new)}건"] + [f"• {k} · {m} ({_when(a)})" for k, m, a in new] + [SITE]
    ok = False
    for c in ids:
        try:
            ok |= bool(_call("sendMessage", chat_id=c, text="\n".join(lines), disable_web_page_preview=True).get("ok"))
        except Exception:
            pass
    if ok:
        _put("tg_seen", json.dumps(sorted(seen | cur), ensure_ascii=False))
    return len(new) if ok else 0
