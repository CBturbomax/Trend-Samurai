"""화면 글꼴 파일(static/42dot-ui-N.woff2) 만들기: 화면에 나오는 글자만 담은 42dot Sans 한 개.

구글 글꼴을 그대로 쓰면 한글이 조각 93개로 나뉘어 화면 하나에 10~36개를 따로 받고, 조각이 올 때마다 화면을 다시 배치해 버벅였음(12/24).
여기 없는 글자(영상 제목 등)는 index.html 의 구글 글꼴 줄이 알아서 채우므로, 문구를 조금 고쳤다고 다시 만들 필요는 없음.
다시 만들 때: python3 scripts/make_font.py 2  → 번호를 올리고, index.html 의 @font-face·preload 와 sw.js 의 파일 이름, unicode-range 를 출력값으로 바꿈.
42dot Sans 는 OFL(자유 배포) 글꼴."""
import glob
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

R = Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"


def chars():
    s = (R / "static/index.html").read_text(encoding="utf-8")
    s = s[s.index("</style>"):]
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    for f in glob.glob(str(R / "seed/*.tsv")) + glob.glob(str(R / "seed/*.txt")):
        s += Path(f).read_text(encoding="utf-8")
    for n in ("other", "amazon", "joint"):   # 화면에 나오는 말이 있는 서버 파일
        s += "".join(re.findall(r'["\'][^"\'\n]*["\']', (R / f"app/{n}.py").read_text(encoding="utf-8")))
    han = {c for c in s if "가" <= c <= "힣"}
    return sorted(han | {chr(i) for i in range(33, 127)} | set("·–—…‘’“”×→←↑↓▲▼●○■□★☆※°±²³℃₩€£¥「」『』％•♪"))


def curl(url, *a):
    return subprocess.run(["curl", "-sSf", "-m", "60", "-A", UA, url, *a], capture_output=True, check=True).stdout


if __name__ == "__main__":
    cs = chars()
    css = curl("https://fonts.googleapis.com/css2?family=42dot+Sans:wght@300..800&display=swap&text=" + urllib.parse.quote("".join(cs))).decode()
    if css.count("@font-face") != 1:   # 글자가 800개쯤 넘으면 구글이 골라 담기를 무시하고 조각 전체를 줌
        sys.exit(f"글자가 너무 많음({len(cs)}개) — chars() 의 범위를 줄일 것")
    out = R / f"static/42dot-ui-{sys.argv[1] if len(sys.argv) > 1 else 1}.woff2"
    out.write_bytes(curl(re.search(r"url\((https:[^)]+)\)", css).group(1)))
    r, xs = [], [0x20] + [ord(c) for c in cs]
    for v in xs:
        if r and v == r[-1][1] + 1:
            r[-1][1] = v
        else:
            r.append([v, v])
    print(out.name, out.stat().st_size, "글자", len(cs))
    print("unicode-range:" + ",".join(f"U+{a:X}" + (f"-{b:X}" if b > a else "") for a, b in r))
