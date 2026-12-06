"""텔레그램 신고가 알림에 붙일 차트 그림(PNG). 키워드 하나 = 그림 한 장, 신고가 난 지표마다 작은 차트 하나.
SVG 로 그린 뒤 서버에 있는 Chromium 으로 찍는다(틱톡 수집과 같은 브라우저)."""
import html
import os

W, PH = 760, 250   # 그림 폭, 차트 한 칸 높이


def _panel(y0, metric, at, pts):
    ks = sorted(pts)
    vals = [pts[k] for k in ks]
    n = len(vals)
    L, R, T, B = 56, 24, y0 + 66, y0 + PH - 30
    mx = max(vals) or 1
    X = lambda i: L + (W - L - R) * (i / max(1, n - 1))
    Y = lambda v: B - (B - T) * (v / mx)
    prev = max(vals[:-1]) if n > 1 else 0
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vals))
    area = path + f" L{X(n - 1):.1f},{B} L{X(0):.1f},{B} Z"
    g = [f'<text x="{L}" y="{y0 + 26}" fill="#e6edf3" font-size="17" font-weight="700">{html.escape(metric)}</text>',
         f'<text x="{W - R}" y="{y0 + 26}" fill="#f85149" font-size="15" font-weight="700" text-anchor="end">신고가 · {html.escape(at)}</text>']
    for f in (0, .5, 1):
        yy = Y(mx * f)
        g.append(f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="#222a33"/>')
        g.append(f'<text x="{L - 8}" y="{yy + 4:.1f}" fill="#7d8996" font-size="11" text-anchor="end">{_fmt(mx * f)}</text>')
    yp = Y(prev)
    g.append(f'<line x1="{L}" x2="{W - R}" y1="{yp:.1f}" y2="{yp:.1f}" stroke="#7d8996" stroke-dasharray="4 4"/>')
    g.append(f'<path d="{area}" fill="#3b82f6" fill-opacity=".12"/>')
    g.append(f'<path d="{path}" fill="none" stroke="#3b82f6" stroke-width="2"/>')
    g.append(f'<circle cx="{X(n - 1):.1f}" cy="{Y(vals[-1]):.1f}" r="5" fill="#f85149"/>')
    g.append(f'<text x="{X(n - 1) - 8:.1f}" y="{Y(vals[-1]) - 9:.1f}" fill="#f85149" font-size="13" font-weight="700" text-anchor="end">{_fmt(vals[-1])}</text>')
    step = max(1, n // 6)
    for i in range(0, n, step):
        g.append(f'<text x="{X(i):.1f}" y="{B + 18}" fill="#7d8996" font-size="11" text-anchor="middle">{ks[i][2:7].replace("-", ".")}</text>')
    return "".join(g)


def _fmt(v):
    v = float(v)
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e4:
        return f"{v / 1e3:.0f}K"
    if v >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{v:.0f}"


def svg(keyword, items):
    """items = [(지표, 시점, {기간: 값})]"""
    h = 56 + PH * len(items)
    body = "".join(_panel(56 + PH * i, m, a, p) for i, (m, a, p) in enumerate(items))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" font-family="NanumGothic, Noto Sans CJK KR, sans-serif">'
            f'<rect width="{W}" height="{h}" fill="#0f1419"/>'
            f'<text x="24" y="38" fill="#ffffff" font-size="24" font-weight="800">▲ {html.escape(keyword)}</text>'
            f'<text x="{W - 24}" y="38" fill="#7d8996" font-size="13" text-anchor="end">점선 = 이전 최고 · Trend Samurai</text>'
            f'{body}</svg>')


def render(charts):
    """charts = [(키워드, items)] → [PNG bytes]. 브라우저는 한 번만 띄움."""
    from playwright.sync_api import sync_playwright
    out = []
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=os.environ.get("KT_CHROMIUM") or None,
                                  args=["--no-sandbox", "--disable-dev-shm-usage"])
            pg = b.new_page(viewport={"width": W, "height": 400}, device_scale_factor=2)
            for kw, items in charts:
                s = svg(kw, items)
                pg.set_content(f'<html><body style="margin:0;background:#0f1419">{s}</body></html>')
                out.append(pg.locator("svg").screenshot())
            b.close()
    finally:
        try:
            from .sources.tiktok import drop_cache
            drop_cache()
        except Exception:
            pass
    return out
