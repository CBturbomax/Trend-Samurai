"""급등 화면 전용 검색어의 주간 검색 지수를 seed/douyin_words.json.gz 에 합침.
쓰기: python3 seed/douyin_words_add.py 새값.json   ({중국어: {주 시작 월요일: 하루 평균 검색 지수}})"""
import gzip
import json
import pathlib
import sys

P = pathlib.Path(__file__).with_name("douyin_words.json.gz")
old = json.loads(gzip.decompress(P.read_bytes())) if P.exists() else {}
for w, v in json.load(open(sys.argv[1], encoding="utf-8")).items():
    m = {**dict(old.get(w, [])), **v}
    ks = sorted(m)
    while ks and not m[ks[0]]:   # 값이 생기기 전 0은 뺌
        ks.pop(0)
    old[w] = [[k, m[k]] for k in ks]
P.write_bytes(gzip.compress(json.dumps(old, ensure_ascii=False, separators=(",", ":")).encode(), 9, mtime=0))
print(len(old), "개")
