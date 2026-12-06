"""텔레그램 신고가 알림에 붙일 차트 그림(PNG). 키워드 하나 = 그림 한 장, 신고가 난 지표마다 작은 차트 하나.
SVG 로 그린 뒤 서버에 있는 Chromium 으로 찍는다(틱톡 수집과 같은 브라우저)."""
import html
import os

ICO = {'amz': '<circle cx="10" cy="10" r="10" fill="#FF9900"/><path d="M5 12.5c3 2 7 2 10 0" fill="none" stroke="#111" stroke-width="1.8" stroke-linecap="round"/><path d="M13.6 11.6l1.6.8-.6 1.7" fill="none" stroke="#111" stroke-width="1.5" stroke-linecap="round"/>', 'reddit': '<circle cx="10" cy="10" r="10" fill="#FF4500"/><ellipse cx="10" cy="11.5" rx="6" ry="4.2" fill="#fff"/><circle cx="7.7" cy="11" r="1" fill="#FF4500"/><circle cx="12.3" cy="11" r="1" fill="#FF4500"/><circle cx="13.6" cy="4.6" r="1.3" fill="#fff"/><path d="M10 7.3 11 4.2 13.6 4.6" stroke="#fff" stroke-width=".9" fill="none"/>', 'yt': '<rect x="0" y="3.5" width="20" height="13" rx="4" fill="#FF0000"/><path d="M8 7v6l5.2-3z" fill="#fff"/>', 'google': '<circle cx="10" cy="10" r="10" fill="#fff"/><path d="M10 4.2a5.8 5.8 0 1 0 5.6 7.1H10V8.9h8" fill="none" stroke="#4285F4" stroke-width="2.6"/><path d="M4.6 7.6A5.8 5.8 0 0 1 14 5.6" fill="none" stroke="#EA4335" stroke-width="2.6"/><path d="M4.4 12.3a5.8 5.8 0 0 0 1.6 2.3" fill="none" stroke="#FBBC05" stroke-width="2.6"/><path d="M6 14.6a5.8 5.8 0 0 0 8 .6" fill="none" stroke="#34A853" stroke-width="2.6"/>', 'pin': '<circle cx="10" cy="10" r="10" fill="#E60023"/><path d="M10.4 3.6c-3.7 0-5.6 2.6-5.6 4.8 0 1.3.5 2.5 1.6 2.9.2.1.3 0 .4-.2l.2-.7c0-.2 0-.3-.1-.4-.3-.4-.5-.9-.5-1.6 0-2.1 1.6-3.9 4.1-3.9 2.2 0 3.5 1.4 3.5 3.2 0 2.4-1.1 4.4-2.6 4.4-.9 0-1.5-.7-1.3-1.6.2-1 .7-2.2.7-2.9 0-.7-.4-1.2-1.1-1.2-.9 0-1.6.9-1.6 2.2 0 .8.3 1.3.3 1.3l-1.1 4.6c-.3 1.4 0 3 0 3.2 0 .1.1.1.2 0 .1-.1 1-1.3 1.4-2.6l.5-2.1c.3.5 1 .9 1.8.9 2.4 0 4-2.2 4-5.1 0-2.2-1.9-4.3-4.7-4.3z" fill="#fff"/>', 'tiktok': '<rect width="20" height="20" rx="5" fill="#000"/><text x="10.8" y="15.2" font-size="13" font-weight="900" text-anchor="middle" fill="#FE2C55">♪</text><text x="9.4" y="14.2" font-size="13" font-weight="900" text-anchor="middle" fill="#25F4EE">♪</text><text x="10" y="14.7" font-size="13" font-weight="900" text-anchor="middle" fill="#fff">♪</text>'}   # 사이트(static/index.html ICO)와 같은 로고
LBL = {"구글 검색": ("google", "검색"), "유튜브 검색": ("yt", "검색"), "핀터레스트 검색": ("pin", "검색"),
       "아마존 검색": ("amz", "검색"), "틱톡 조회수": ("tiktok", "조회수"), "레딧 글 수": ("reddit", "글 수")}
COL = {"구글 검색": "#4285F4", "유튜브 검색": "#FF0000", "레딧 글 수": "#FF4500", "틱톡 조회수": "#25F4EE",
       "핀터레스트 검색": "#E60023", "아마존 검색": "#FF9900"}   # 사이트 지표 색과 같음
SPIKE = ("2026-03-15", "2026-07-05")   # 구글 일괄 급등 구간(사이트 차트와 같음): 바깥 최고로 잘라 그림

W, PH = 820, 250   # 그림 폭, 차트 한 칸 높이


def _panel(y0, metric, at, pts, prev=None):
    ks = sorted(pts)
    vals = [pts[k] for k in ks]
    cut = False
    if metric in ("구글 검색", "유튜브 검색"):
        out = [v for k, v in zip(ks, vals) if not (SPIKE[0] <= k[:10] <= SPIKE[1])]
        if out and any(v > max(out) for k, v in zip(ks, vals) if SPIKE[0] <= k[:10] <= SPIKE[1]):
            cap = max(out)
            vals = [min(v, cap) if SPIKE[0] <= k[:10] <= SPIKE[1] else v for k, v in zip(ks, vals)]
            cut = True
    n = len(vals)
    L, R, T, B = 56, 24, y0 + 66, y0 + PH - 30
    mx = max(vals) or 1
    X = lambda i: L + (W - L - R) * (i / max(1, n - 1))
    Y = lambda v: B - (B - T) * (v / mx)
    prev = min(prev, mx) if prev is not None else (max(vals[:-1]) if n > 1 else 0)   # 전고점 = 신고가 판정에 쓴 기간의 최고
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vals))
    area = path + f" L{X(n - 1):.1f},{B} L{X(0):.1f},{B} Z"
    ic, word = LBL.get(metric, (None, metric))
    g = [f'<svg x="{L}" y="{y0 + 6}" width="26" height="26" viewBox="0 0 20 20">{ICO[ic]}</svg>' if ic else '',
         f'<text x="{L + (34 if ic else 0)}" y="{y0 + 26}" fill="#e6edf3" font-size="18" font-weight="700">{html.escape(word)}</text>',
         f'<text x="{L + (34 if ic else 0) + 18 * len(word) + 10}" y="{y0 + 26}" fill="#7d8996" font-size="12">3~7월 구글 일괄 급등은 잘라 표시</text>' if cut else '',
         f'<text x="{W - R}" y="{y0 + 26}" fill="#f85149" font-size="15" font-weight="700" text-anchor="end">신고가 · {html.escape(when(metric, at))}</text>']
    for f in (0, .5, 1):
        yy = Y(mx * f)
        g.append(f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="#222a33"/>')
        g.append(f'<text x="{L - 8}" y="{yy + 4:.1f}" fill="#7d8996" font-size="11" text-anchor="end">{_fmt(mx * f)}</text>')
    yp = Y(prev)
    g.append(f'<line x1="{L}" x2="{W - R}" y1="{yp:.1f}" y2="{yp:.1f}" stroke="#7d8996" stroke-dasharray="4 4"/>')
    g.append(f'<text x="{L + 6}" y="{yp - 6:.1f}" fill="#c9d1d9" font-size="12" font-weight="700" stroke="#0f1419" stroke-width="3" paint-order="stroke">전고점 {_fmt(prev)}</text>')
    c = COL.get(metric, "#3b82f6")
    g.append(f'<path d="{area}" fill="{c}" fill-opacity=".14"/>')
    g.append(f'<path d="{path}" fill="none" stroke="{c}" stroke-width="2.2"/>')
    g.append(f'<circle cx="{X(n - 1):.1f}" cy="{Y(vals[-1]):.1f}" r="6" fill="#fff" stroke="{c}" stroke-width="3"/>')
    g.append(f'<text x="{X(n - 1) - 8:.1f}" y="{Y(vals[-1]) - 9:.1f}" fill="#ffffff" font-size="13" font-weight="700" text-anchor="end">{_fmt(vals[-1])}</text>')
    step = max(1, n // 8)
    for i in range(step, n, step):   # 눈금마다 그때 값(최근 값 근처는 생략)
        if X(n - 1) - X(i) > 70:
            g.append(f'<circle cx="{X(i):.1f}" cy="{Y(vals[i]):.1f}" r="3" fill="{c}"/>')
            g.append(f'<text x="{X(i):.1f}" y="{Y(vals[i]) - 9:.1f}" fill="#c9d1d9" font-size="12" text-anchor="middle" '
                     f'stroke="#0f1419" stroke-width="3" paint-order="stroke">{_fmt(vals[i])}</text>')
    for i in range(0, n, step):
        g.append(f'<text x="{X(i):.1f}" y="{B + 18}" fill="#7d8996" font-size="11" text-anchor="middle">{ks[i][2:7].replace("-", ".")}</text>')
    return "".join(g)


def when(metric, at):
    """사이트 '신고가 기록'과 같은 표기: 주 → 11/22~28, 월 → 11월."""
    import datetime as dt
    if len(at) == 7 or (metric in ("레딧 글 수", "틱톡 조회수", "아마존 검색") and at.endswith("-01")):
        return f"{int(at[5:7])}월"
    a = dt.date.fromisoformat(at[:10]); b = a + dt.timedelta(6)
    return f"{a.month}/{a.day}~{b.day}" if a.month == b.month else f"{a.month}/{a.day}~{b.month}/{b.day}"


def _fmt(v):
    v = float(v)
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e4:
        return f"{v / 1e3:.0f}K"
    if v >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{v:.0f}"


def _tw(t, size):
    """글자 폭 어림(굵은 글꼴): 한글·한자 1em, 영문 대문자 0.68em, 나머지 0.56em."""
    return sum(size * (1.0 if ord(c) > 0x2E80 else 0.68 if c.isupper() else 0.3 if c in " .,'" else 0.56) for c in t)


def svg(keyword, items):
    """items = [(지표, 시점, {기간: 값})]"""
    h = 56 + PH * len(items)
    bx = 24 + 34 + _tw(keyword, 24) + 2   # '신고가' 딱지: 키워드 바로 오른쪽
    body = "".join(_panel(56 + PH * i, *it) for i, it in enumerate(items))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" font-family="NanumGothic, Noto Sans CJK KR, sans-serif">'
            f'<rect width="{W}" height="{h}" fill="#0f1419"/>'
            f'<text x="24" y="38" fill="#ffffff" font-size="24" font-weight="800">▲ {html.escape(keyword)}</text>'
            f'<rect x="{bx}" y="14" width="74" height="32" rx="6" fill="#f85149"/>'
            f'<text x="{bx + 37}" y="37" fill="#ffffff" font-size="18" font-weight="800" text-anchor="middle">신고가</text>'
            f'<text x="{W - 24}" y="38" fill="#7d8996" font-size="13" text-anchor="end">점선 = 전고점</text>'
            f'{body}</svg>')


def _mini(x0, y0, w, h, metric, pts):
    """다른 채널 현황 한 칸(최근 2년): 로고 + 이름 + 전고점 대비 %."""
    ks = sorted(pts)[-104:] if len(pts) > 40 else sorted(pts)
    vals = [pts[k] for k in ks]
    if metric in ("구글 검색", "유튜브 검색"):
        out = [v for k, v in zip(ks, vals) if not (SPIKE[0] <= k[:10] <= SPIKE[1])]
        if out:
            vals = [min(v, max(out)) if SPIKE[0] <= k[:10] <= SPIKE[1] else v for k, v in zip(ks, vals)]
    n, mx = len(vals), max(vals) or 1
    L, R, T, B = x0 + 14, x0 + w - 14, y0 + 44, y0 + h - 24
    X = lambda i: L + (R - L) * (i / max(1, n - 1))
    Y = lambda v: B - (B - T) * (v / mx)
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vals))
    ic, word = LBL.get(metric, (None, metric))
    g = [f'<rect x="{x0 + 4}" y="{y0 + 4}" width="{w - 8}" height="{h - 8}" rx="8" fill="#151b22"/>',
         f'<svg x="{L}" y="{y0 + 12}" width="22" height="22" viewBox="0 0 20 20">{ICO[ic]}</svg>' if ic else '',
         f'<text x="{L + 30}" y="{y0 + 29}" fill="#e6edf3" font-size="15" font-weight="700">{html.escape(word)}</text>',

         f'<path d="{path} L{X(n - 1):.1f},{B} L{X(0):.1f},{B} Z" fill="{COL.get(metric, "#8b949e")}" fill-opacity=".12"/>',
         f'<path d="{path}" fill="none" stroke="{COL.get(metric, "#8b949e")}" stroke-width="1.8"/>',
         f'<circle cx="{X(n - 1):.1f}" cy="{Y(vals[-1]):.1f}" r="4" fill="#fff" stroke="{COL.get(metric, "#8b949e")}" stroke-width="2"/>',
         f'<text x="{R}" y="{Y(vals[-1]) - 8:.1f}" fill="#e6edf3" font-size="11" font-weight="700" text-anchor="end">{_fmt(vals[-1])}</text>']
    span = (int(ks[-1][:4]) - int(ks[0][:4])) * 12 + int(ks[-1][5:7]) - int(ks[0][5:7])
    every = 3 if span <= 27 else 6 if span <= 54 else 12   # 날짜 눈금: 8개 안팎이 되게 3·6·12달마다
    im = max(range(n - 1), key=lambda i: vals[i]) if n > 1 else 0   # 전고점(마지막 점 빼고 최고)
    show_top = n > 1
    near = X(n - 1) - X(im) < 70   # 최근 값 바로 옆이면 글씨를 점 아래로(최근 값 글씨와 안 겹치게)
    if show_top:
        c = COL.get(metric, "#8b949e")
        g.append(f'<circle cx="{X(im):.1f}" cy="{Y(vals[im]):.1f}" r="4" fill="{c}" stroke="#fff" stroke-width="1.5"/>')
        g.append(f'<text x="{X(im) - (6 if near else 0):.1f}" y="{Y(vals[im]) - 9:.1f}" fill="#ffffff" font-size="11" font-weight="700" '
                 f'text-anchor="{"end" if near else "start" if X(im) - L < 30 else "middle"}" stroke="#151b22" stroke-width="3" paint-order="stroke">전고점 {_fmt(vals[im])}</text>')
    seen, lastx = set(), -99
    for i, k in enumerate(ks):
        m = k[:7]
        if m in seen or (int(m[5:]) - 1) % every or X(i) - lastx < 46:   # 달이 비어 눈금이 붙으면 건너뜀(23.04·24.01 겹침)
            continue
        seen.add(m)
        lastx = X(i)
        if X(n - 1) - X(i) > 64 and not (show_top and -20 < X(im) - X(i) < (115 if near else 50) and X(i) - X(im) < 50):   # 눈금마다 그때 값(마지막 값과 겹치면 생략)
            g.append(f'<circle cx="{X(i):.1f}" cy="{Y(vals[i]):.1f}" r="2.5" fill="{COL.get(metric, "#8b949e")}"/>')
            g.append(f'<text x="{X(i):.1f}" y="{Y(vals[i]) - 7:.1f}" fill="#c9d1d9" font-size="10" text-anchor="{"start" if X(i) - L < 16 else "middle"}" '
                     f'stroke="#151b22" stroke-width="3" paint-order="stroke">{_fmt(vals[i])}</text>')
        g.append(f'<line x1="{X(i):.1f}" x2="{X(i):.1f}" y1="{T}" y2="{B}" stroke="#222a33"/>')
        g.append(f'<text x="{X(i):.1f}" y="{B + 16}" fill="#8b949e" font-size="10" text-anchor="{"start" if X(i) - L < 16 else "middle"}">{m[2:].replace("-", ".")}</text>')
    return "".join(g)


def svg_others(keyword, items):
    """items = [(지표, {기간: 값})] → 2열 작은 차트(신고가 안 난 채널들 지금 어디쯤인지)."""
    cw, ch = W // 2, 170
    rows = (len(items) + 1) // 2
    h = 56 + ch * rows + 8
    body = "".join(_mini((i % 2) * cw, 56 + (i // 2) * ch, cw, ch, m, p) for i, (m, p) in enumerate(items))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" font-family="NanumGothic, Noto Sans CJK KR, sans-serif">'
            f'<rect width="{W}" height="{h}" fill="#0f1419"/>'
            f'<text x="24" y="38" fill="#ffffff" font-size="22" font-weight="800">{html.escape(keyword)} · 나머지 채널 추이</text>'
            f'{body}</svg>')


def render_svgs(svgs):
    """SVG 문자열들 → PNG bytes 목록. 브라우저는 한 번만 띄움."""
    from playwright.sync_api import sync_playwright
    out = []
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=os.environ.get("KT_CHROMIUM") or None,
                                  args=["--no-sandbox", "--disable-dev-shm-usage"])
            pg = b.new_page(viewport={"width": W, "height": 400}, device_scale_factor=2)
            for s in svgs:
                pg.set_content(f'<html><body style="margin:0;background:#0f1419">{s}</body></html>')
                out.append(pg.locator("body > svg").screenshot())
            b.close()
    finally:
        try:
            from .sources.tiktok import drop_cache
            drop_cache()
        except Exception:
            pass
    return out


def render(charts):
    """charts = [(키워드, items)] → [PNG bytes] (신고가 차트만)."""
    return render_svgs([svg(kw, items) for kw, items in charts])
