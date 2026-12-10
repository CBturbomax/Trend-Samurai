# 월마트 블로키 (기타 지표용 데이터)

- `reviews.csv` : 월마트 상품 페이지의 **글 리뷰** 작성일 (2026-12-10 1회 수집, 상위 18개 제품). 별점만 남긴 평가는 날짜가 없어 빠짐. incentivized=1 은 월마트 '인센티브 리뷰' 표시.
- `daily_listing.csv` : 매일 1회, 월마트 '블로키' 브랜드 페이지 베스트셀러순 전체(약 200개)의 순위·별점 수. Claude 예약 작업이 이어 붙임(레일웨이에 KT_APISH_KEY 를 넣으면 서버가 API.SH 로 직접 받음).
- 출처: walmart.com/browse/blokees (sort=best_seller), walmart.com/reviews/product/{id}. 자체 수집, 공식 수치 아님.
