"""구글 트렌드 '혼자 팍 튀었다 바로 돌아오는' 점(1~3주짜리 튐) 찾기. 차트 축·전고점 계산에서 뺀다."""


def lone_spikes(vals, w=6, k=3.0, gap=20):
    """vals: 시간순 값. 앞뒤 w칸(바로 옆 칸 제외)의 중앙값보다 k배 이상 + gap 이상 높으면 튐.
    마지막 2칸은 뒤를 아직 모르니 판단 안 함(새 신고가를 지우지 않게)."""
    out, n = set(), len(vals)
    for i in range(n - 2):
        v = vals[i]
        if v is None:
            continue
        nb = [x for x in vals[max(0, i - w):max(0, i - 1)] + vals[i + 2:i + w + 1] if x is not None]
        if len(nb) < 4:
            continue
        nb.sort()
        base = nb[len(nb) // 2]
        if v >= k * max(base, 1) and v - base >= gap:
            out.add(i)
    return out


def clip(ks, vals, window=None):
    """튄 점(+ window 구간)을 나머지 최고로 자름. (새 값들, 잘랐는지)"""
    bad = lone_spikes(vals)
    if window:
        bad |= {i for i, k in enumerate(ks) if window[0] <= k[:10] <= window[1]}
    ok = [v for i, v in enumerate(vals) if i not in bad and v is not None]
    if not ok:
        return vals, False
    cap = max(ok)
    new = [min(v, cap) if i in bad and v is not None else v for i, v in enumerate(vals)]
    return new, new != vals
