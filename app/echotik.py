"""에코틱에서 받아 둔 틱톡샵 매장 하루 판매량(에코틱 추정치) → 월~일 주간 판매량. 과거 자료로만 씀(더 받지 않음).

- 2026-12-29 에 무료 호출로 받음: 메디큐브 7/3~, 샤크 홈·샤크 뷰티 9/28~ 모두 12/27 까지(echotik_day 표). 닌자 키친은 두 주만 받다가 끝나 쓰지 않음.
- 무료 호출은 48번쯤에서 끝남(402). 유료는 월 139달러부터라 그 뒤 주는 DataXAPI(app/ttshop.py)로 이어 붙임(사용자 결정 2026-12-29).
- 과거를 더 받으려면: GET https://open.echotik.live/api/v3/echotik/seller/trend (seller_id, start_date, end_date, page_num, page_size≤10, Basic 인증, 최근 180일). 받는 코드는 커밋 29b9959.
- 판매액(gmv)은 쓰지 않음: 개당 40~180달러로 흔들림.
- 하루 0개·다음 날 두 배처럼 하루씩 밀린 날이 있음(8/8·8/9) → 하루 값은 보여 주지 않고 7일이 다 찬 주만 더함.
- 하루 판매량의 합과 누적 판매량의 차이는 대개 맞지만 11월 중순 두 주는 누적이 27~35% 더 늘었음 → 작은 쪽인 하루 판매량을 씀.
"""
import datetime as dt

from .db import q, x

LAST = "2026-12-27"   # 받아 둔 마지막 일요일


def init():
    x("""CREATE TABLE IF NOT EXISTS echotik_day(
          brand TEXT, day TEXT, sold INTEGER, gmv REAL, sold_all INTEGER, gmv_all REAL, PRIMARY KEY(brand, day))""")


def weeks(brand):
    """{일요일: 월~일 판매량}. 7일이 다 있는 주만. 마지막 주까지 못 받은 매장은 빈 값(선이 끊겨 안 팔린 것처럼 보임)."""
    D = {r["day"]: r["sold"] for r in q("SELECT day, sold FROM echotik_day WHERE brand=? AND sold IS NOT NULL", (brand,))}
    out = {}
    for d in sorted(D):
        e = dt.date.fromisoformat(d)
        if e.weekday() == 6:
            w = [D.get((e - dt.timedelta(days=i)).isoformat()) for i in range(7)]
            if None not in w:
                out[d] = sum(w)
    return out if LAST in out else {}
