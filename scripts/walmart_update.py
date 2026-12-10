"""월마트 블로키 기타 지표 — 예약 작업(Claude)이 받아 온 자료를 seed CSV 에 합침.

사용: python3 scripts/walmart_update.py <작업 폴더> [날짜 YYYY-MM-DD]
작업 폴더 안:
  listing.txt        베스트셀러순 목록, 한 줄에 '쪽|쪽 안 순서|별점 수|상품번호|상품명' (별점 없으면 빈칸)
  reviews/<상품번호>.txt   그 상품 리뷰 페이지(최신순, 한 쪽 50개) — 한 줄에 'YYMMDD' + 'I'(인센티브) 또는 '-'
결과: seed/other/walmart_blokees/daily_listing.csv 에 그날 목록을 넣고(같은 날은 교체),
      reviews.csv 에서 받은 날짜들의 그 상품 줄을 새로 받은 것으로 바꿈(쪽이 꽉 찼으면 가장 오래된 날은 잘렸을 수 있어 건드리지 않음).
"""
import csv
import datetime as dt
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1] / "seed" / "other" / "walmart_blokees"
LIST, REV = ROOT / "daily_listing.csv", ROOT / "reviews.csv"


def main(work, day):
    work = pathlib.Path(work)
    rows = []
    for ln in (work / "listing.txt").read_text(encoding="utf-8").splitlines():
        p = ln.strip().split("|", 4)
        if len(p) == 5 and p[0].isdigit() and p[1].isdigit():
            rows.append(((int(p[0]) - 1) * 40 + int(p[1]), p[3].strip(), p[4].strip(), p[2].strip()))
    if len(rows) < 40:
        sys.exit(f"목록이 너무 짧음({len(rows)}줄) — 합치지 않음")
    rows.sort()
    old = [r for r in csv.DictReader(LIST.open(encoding="utf-8"))] if LIST.exists() else []
    old = [r for r in old if r["date"] != day]
    with LIST.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "rank", "walmart_id", "title", "ratings"])
        for r in old:
            w.writerow([r["date"], r["rank"], r["walmart_id"], r["title"], r["ratings"]])
        for rank, pid, title, n in rows:
            w.writerow([day, rank, pid, title, n])
    titles = {pid: title for _, pid, title, _ in rows}

    revs = list(csv.DictReader(REV.open(encoding="utf-8"))) if REV.exists() else []
    known = {r["walmart_id"]: r["product"] for r in revs}
    changed = 0
    for f in sorted((work / "reviews").glob("*.txt")):
        pid = f.stem
        got = []
        for ln in f.read_text(encoding="utf-8").split():
            ln = ln.strip()
            if len(ln) >= 6 and ln[:6].isdigit():
                got.append(("20" + ln[0:2] + "-" + ln[2:4] + "-" + ln[4:6], "1" if ln[6:7] == "I" else "0"))
        if not got:
            continue
        days = sorted({d for d, _ in got})
        if len(got) >= 50:
            days = days[1:]
        keep = set(days)
        title = known.get(pid) or titles.get(pid) or pid
        revs = [r for r in revs if not (r["walmart_id"] == pid and r["date"] in keep)]
        revs += [{"date": d, "walmart_id": pid, "product": title, "ip": "", "incentivized": i} for d, i in got if d in keep]
        changed += 1
    revs.sort(key=lambda r: (r["date"], r["walmart_id"]), reverse=True)
    with REV.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "walmart_id", "product", "ip", "incentivized"])
        for r in revs:
            w.writerow([r["date"], r["walmart_id"], r["product"], r.get("ip", ""), r["incentivized"]])
    print(f"{day}: 목록 {len(rows)}개, 리뷰 갱신 상품 {changed}개, 리뷰 줄 {len(revs)}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else dt.datetime.utcnow().date().isoformat())
