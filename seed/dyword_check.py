"""검색어 합치기·빼기 검산: 검색을 임의로 만들어 낱말마다 '그 말이 들어간 검색'을 세고, 합친 값이 정답과 같은지 봄.
dyword_merge.tsv 를 고치면 돌릴 것: python3 seed/dyword_check.py"""
import pathlib
import random
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app import douyin_brand as B

N = lambda s: s.replace(" ", "").lower()
random.seed(1)
G, bad = {}, 0
for w, z, _, k in B._pairs():
    G.setdefault(z, [[z], []])[k != "+"].append(w)
for z, (ws, cut) in G.items():
    for _ in range(40):
        q = [(random.choice(ws + cut) + random.choice(["", "多少钱", "官方"]), random.randint(1, 999)) for _ in range(60)]
        has = lambda t, l: any(N(a) in N(t) for a in l)
        cnt = {a: sum(v for t, v in q if has(t, [a])) for a in ws + cut}
        if sum(cnt[a] * k for a, k in B._union(ws, cut).items()) != sum(v for t, v in q if has(t, ws) and not has(t, cut)):
            bad += 1
            print("틀림", z)
            break
print(len(G), "개 브랜드, 틀림", bad)
