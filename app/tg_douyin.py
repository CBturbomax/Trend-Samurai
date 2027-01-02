"""더우인(중국 틱톡) 검색 지수 차트를 키워드마다 사진 한 장씩 봇과 본인의 1:1 대화방으로. 한 묶음(ROUND)에 키워드마다 한 번만 보냄."""
import datetime as dt
import html
import json
import time

import requests

from . import tg, tgchart
from .db import q, x

ROUND = "2027-01-02"    # 사용자가 보내 달라고 한 날. 같은 묶음은 다시 안 보냄
W, H = 820, 430
NAMES = [l.split("=") for l in """popmart=팝마트
labubu=라부부
pop mart twinkle twinkle=팝마트 싱싱런
blokees=블로키
52toys=52토이즈
miniso=미니소
jellycat=젤리캣
sanrio=산리오
kuromi=쿠로미
chiikawa=치이카와
gundam=건담
bandai=반다이
pokemon cards=포켓몬 카드
nintendo switch=닌텐도
buldak=불닭볶음면
sushiro=스시로
yakult=야쿠르트
chagee=차지 (패왕차희)
mixue=미쉐
luckin coffee=루이싱커피
muji=무인양품
uniqlo=유니클로
arcteryx=아크테릭스
salomon=살로몬
on running=온러닝
hoka=호카
lululemon=룰루레몬
onitsuka tiger=오니츠카타이거
asics=아식스
nike=나이키
anta shoes=안타
li-ning=리닝
birkenstock=버켄스탁
crocs=크록스
ugg=어그
yonex=요넥스
prada=프라다
miu miu=미우미우
laopu gold=라오푸골드
mao geping=마오거핑
proya=프로야
giant biogene=커푸메이 (자이언트 바이오진)
forest cabin skincare=린칭쉬안
estee lauder=에스티로더
lancome=랑콤
loreal=로레알
la roche posay=라로슈포제
laneige=라네즈
sulwhasoo=설화수
shiseido=시세이도
anessa=아네사
dji=디제이아이
insta360=인스타360
anker=앤커
ugreen=유그린
roborock=로보락
instax=즉석카메라 (인스탁스)""".split("\n")]


def fmt(v):
    m = v / 1e4
    return f"{m:.0f}만" if m >= 9.95 else f"{m:.1f}만" if m >= 1 else f"{v:,.0f}"


def yoy(pts):
    """최근 13주 평균을 1년 전 같은 13주와 견준 %."""
    ks = sorted(pts)
    a, b = [pts[k] for k in ks[-13:]], [pts[k] for k in ks[-65:-52]]
    return round((sum(a) / len(a) / (sum(b) / len(b)) - 1) * 100) if len(b) == 13 and sum(b) else None


def svg(name, pts):
    ks = sorted(pts)
    vs, D = [pts[k] for k in ks], [dt.date.fromisoformat(k) for k in ks]
    L, R, T, B = 74, W - 62, 100, H - 58
    mx = max(vs) * 1.12
    X = lambda d: L + (R - L) * ((d - D[0]).days / max(1, (D[-1] - D[0]).days))
    Y = lambda v: B - (B - T) * v / mx
    c, n = "#FE2C55", len(ks)
    g = [f'<rect width="{W}" height="{H}" fill="#0f1419"/><svg x="26" y="24" width="34" height="34" viewBox="0 0 20 20">{tgchart.ICO["tiktok"]}</svg>',
         f'<text x="72" y="51" fill="#fff" font-size="29" font-weight="800">{html.escape(name)} · 더우인 검색 지수 (주간)</text>']
    for f in (0, .25, .5, .75, 1):
        v = mx * f
        g.append(f'<line x1="{L}" x2="{R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#26303a"/><text x="{L - 10}" y="{Y(v) + 5:.1f}" fill="#fff" font-size="15" font-weight="700" text-anchor="end">{fmt(v)}</text>')
    for y in range(D[0].year, D[-1].year + 1):
        d = max(dt.date(y, 1, 1), D[0])
        if y == D[0].year and len(ks) > 60 and (dt.date(y + 1, 1, 1) - D[0]).days < 150:
            continue
        g.append(f'<line x1="{X(d):.1f}" x2="{X(d):.1f}" y1="{T}" y2="{B}" stroke="#26303a"/><text x="{X(d):.1f}" y="{B + 26}" fill="#fff" font-size="16" font-weight="700" text-anchor="middle">{y % 100}년</text>')
    p = " ".join(f"{'L' if i else 'M'}{X(d):.1f},{Y(v):.1f}" for i, (d, v) in enumerate(zip(D, vs)))
    g.append(f'<path d="{p} L{R},{B} L{L},{B} Z" fill="{c}" fill-opacity=".14"/><path d="{p}" fill="none" stroke="{c}" stroke-width="2.6" stroke-linejoin="round"/>')
    lab = []   # 놓인 글씨 자리
    def put(i, size, col):
        t = fmt(vs[i]); w = size * .62 * len(t) + 6
        cx, cy = min(X(D[i]), W - w / 2 - 6), Y(vs[i]) - 11
        for a, b, aw, ah in lab:
            if abs(a - cx) < (aw + w) / 2 and abs(b - cy) < (ah + size) / 2 + 2:
                return
        lab.append((cx, cy, w, size))
        g.append(f'<circle cx="{X(D[i]):.1f}" cy="{Y(vs[i]):.1f}" r="{6 if i == n - 1 else 4}" fill="{col}" stroke="#0f1419" stroke-width="1.5"/>'
                 f'<text x="{cx:.1f}" y="{cy:.1f}" fill="{col}" font-size="{size}" font-weight="800" text-anchor="middle" stroke="#0f1419" stroke-width="4" paint-order="stroke">{t}</text>')
    put(n - 1, 23, "#FFCB05")
    tops = {}   # 반기마다 가장 높은 주
    for i, d in enumerate(D):
        k = (d.year, d.month > 6)
        if k not in tops or vs[i] > vs[tops[k]]:
            tops[k] = i
    for i in sorted(tops.values(), key=lambda i: -vs[i]):
        put(i, 17, "#FF7A93")
    g.append(f'<text x="{W - 24}" y="{H - 10}" fill="#9aa7b4" font-size="13" text-anchor="end">자료: 더우인 지수 · 검색 횟수 아님</text>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" font-family="NanumGothic, Noto Sans CJK KR, sans-serif">{"".join(g)}</svg>'


def items():
    out = []
    for k, name in NAMES:
        r = q("SELECT id FROM keywords WHERE name=?", (k,))
        pts = {p["week"]: p["value"] for p in q("SELECT week,value FROM trends_w WHERE keyword_id=? AND gprop='douyin' AND geo='CN' AND partial=0", (r[0]["id"],))} if r else {}
        if len(pts) > 10:
            out.append((k, name, pts))
        else:
            print("더우인 사진: 자료 없음", k, flush=True)
    return out


def run():
    key = f"dy_tg:{ROUND}"
    done = set(json.loads(tg._meta(key) or "[]"))
    todo = [i for i in items() if i[0] not in done]
    if not todo or not tg._tok():
        return
    me = [c for c in tg.chats() if c > 0]   # 봇과 1:1 로 이야기한 사람 = 본인 한 명이어야 함
    if len(me) != 1:
        print("더우인 사진: 1:1 대화방이", len(me), "개 → 멈춤", flush=True)
        return
    chat = me[0]
    c = tg._call("getChat", chat_id=chat).get("result") or {}
    who = " ".join(str(c.get(k) or "") for k in ("first_name", "last_name", "username")).strip()
    if not any(w in who.lower() for w in ("cb", "chan", "park", "찬범")):
        print("더우인 사진: 받는 사람 이름이 본인과 달라 멈춤", flush=True)
        return
    print("더우인 사진: 본인 1:1 대화방 확인,", len(todo), "장 시작", flush=True)
    for j in range(0, len(todo), 15):
        part = todo[j:j + 15]
        for (k, name, pts), png in zip(part, tgchart.render_svgs([svg(n, p) for _, n, p in part])):
            y = yoy(pts)
            cap = f"<b>{html.escape(name)}</b> · 더우인 검색" + (f"\n최근 13주, 1년 전보다 {y:+d}%" if y is not None else "")
            ok = False
            for _ in range(4):
                r = requests.post(f"https://api.telegram.org/bot{tg._tok()}/sendPhoto", timeout=90, files={"photo": ("c.png", png, "image/png")},
                                  data={"chat_id": chat, "caption": cap, "parse_mode": "HTML", "disable_notification": bool(done)}).json()
                if r.get("ok"):
                    ok = True
                    break
                wait = (r.get("parameters") or {}).get("retry_after")
                if not wait:
                    print("더우인 사진 실패:", k, r.get("description"), flush=True)
                    break
                time.sleep(wait + 1)
            if ok:
                done.add(k)
                x("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (key, json.dumps(sorted(done)), time.time()))
            time.sleep(3.2)   # 채널은 1분 20건 한도
    print("더우인 사진: 끝", len(done), "장 보냄", flush=True)


def start():
    import threading

    def go():
        time.sleep(15)
        for n in range(8):   # 연결이 끊기면 20초 쉬고 이어서(보낸 것은 적어 둬서 다시 안 보냄)
            try:
                return run()
            except Exception as e:   # 토큰이 든 주소가 기록에 남지 않게 종류만
                print("더우인 사진 오류:", type(e).__name__, n + 1, flush=True)
                time.sleep(20)
    threading.Thread(target=go, daemon=True, name="dytg").start()
