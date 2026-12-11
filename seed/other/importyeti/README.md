# 임포트예티 미국 해상 수입 (기타 지표)

미국 세관(CBP) 공개 선하증권을 임포트예티 화면에서 사람이 조회한 월별 값. 열: month, shipments(선적 건수), teu, tons(총중량 톤).

- samyang.csv : 삼양 아메리카(캘리포니아 브레아) 수입 — 최근 12개월 삼양식품 미국 선적의 약 95%
- apr.csv : APR US(캘리포니아 어바인) 수입 — 2026년은 거의 전부 메디큐브·에이프릴스킨
- silicon2.csv : 실리콘투가 보낸 미국 선적 전체 — 최근 12개월 약 96%가 스타일코리안
- bandai.csv : 반다이 로지팔 아메리카(일리노이 이타스카) 수입 — 반다이남코 미국 물류 법인
- blokees.csv : 블로키 테크놀로지(캘리포니아 패서디나) 수입 — 2026년 2월 첫 수입
- binggrae.csv : 빙그레가 보낸 미국 선적 전체(수출자 기준)

서버가 임포트예티에 직접 접속하지 않음. 한 달에 한 번 Claude 예약 작업이 사용자 크롬에서 여섯 페이지를 열어 확인하고 이 폴더의 csv 와 checked.txt(확인한 날짜)를 고쳐 올림.
최근 1~2개월은 세관 자료가 늦게 붙어 늘 수 있어서, 매번 2023-01부터 전체를 다시 덮어씀.

## 매달 갱신할 페이지 (파일 ← 주소, 시작 달)
- samyang.csv ← https://www.importyeti.com/company/samyang-america (2023-01)
- apr.csv ← https://www.importyeti.com/company/apr-us (2023-01)
- silicon2.csv ← https://www.importyeti.com/supplier/silicon2 (2023-01)
- bandai.csv ← https://www.importyeti.com/company/bandai-logipal-america (2023-01)
- blokees.csv ← https://www.importyeti.com/company/blokees-technology (2026-02)
- binggrae.csv ← https://www.importyeti.com/supplier/binggrae (2023-01)
