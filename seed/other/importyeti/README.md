# 임포트예티 미국 해상 수입 (기타 지표)

미국 세관(CBP) 공개 선하증권을 임포트예티 화면에서 사람이 조회한 월별 값. 화면 제목은 받는 회사 기준("…이 받은")과 보낸 회사 기준("…가 미국으로 보낸")을 가려 씀(app/other.py SHIP). 열: month, shipments(선적 건수), teu, tons(총중량 톤).

- samyang.csv : 삼양 아메리카(캘리포니아 브레아) 수입 — 최근 12개월 삼양식품 미국 선적의 약 95%
- apr.csv : APR US(캘리포니아 어바인) 수입 — 2026년은 거의 전부 메디큐브·에이프릴스킨
- silicon2.csv : 실리콘투가 보낸 미국 선적 전체 — 최근 12개월 약 96%가 스타일코리안
- bandai.csv : 반다이 로지팔 아메리카(일리노이 이타스카) 수입 — 반다이남코 미국 물류 법인
- blokees.csv : 블로키 싱가포르(Bloks Singapore, 2025-06~) + 홍콩(China Bloks Holding, 2024-05~) 법인이 미국으로 보낸 것. 받는 곳은 블로키 미국 법인·파이 테크놀로지·유통사들 (2026-12-22 전에는 미국 법인이 받은 것만 넣었음)
- blokees_wm.csv : 월마트 직납 — 위탁 공장 쿤산 하이후이(Kunshan Haihui Precision)가 월마트 본사로 바로 보낸 것. 보낸 곳 표기가 둘(쿤산 하이후이 이름 / Expeditors O/B 쿤산 하이후이)이라 더함. 두 페이지 모두 받는 곳이 월마트 100%, 품목은 Blokees Toys, 2025-07 첫 기록
- binggrae.csv : 빙그레가 보낸 미국 선적 전체(수출자 기준)

서버가 임포트예티에 직접 접속하지 않음. 한 달에 한 번 Claude 예약 작업이 사용자 크롬에서 여섯 페이지를 열어 확인하고 이 폴더의 csv 와 checked.txt(확인한 날짜)를 고쳐 올림.
최근 1~2개월은 세관 자료가 늦게 붙어 늘 수 있어서, 매번 2023-01부터 전체를 다시 덮어씀.

## 매달 갱신할 페이지 (파일 ← 주소, 시작 달)
- samyang.csv ← https://www.importyeti.com/company/samyang-america (2023-01)
- apr.csv ← https://www.importyeti.com/company/apr-us (2023-01)
- silicon2.csv ← https://www.importyeti.com/supplier/silicon2 (2023-01)
- bandai.csv ← https://www.importyeti.com/company/bandai-logipal-america (2023-01)
- blokees.csv ← https://www.importyeti.com/supplier/bloks-singapore + https://www.importyeti.com/supplier/china-bloks-holding 를 달마다 더함 (2024-05)
- blokees_wm.csv ← https://www.importyeti.com/supplier/kunshan-haihui-precision + https://www.importyeti.com/supplier/expeditors-o-b-kunshan-haihui 를 달마다 더함 (2024-05)
  - 블로키 두 파일은 덜 찬 이번 달도 넣고, app/other.py 의 SHIP_TWO 에서 asof(페이지의 ImportYeti synced 날짜)를 같이 고침. 그 달은 흐리게 그리고 전년비·신고가에서 뺌
- binggrae.csv ← https://www.importyeti.com/supplier/binggrae (2023-01)
- casio.csv ← https://www.importyeti.com/company/casio-america (2018-01) — 카시오 미국 법인. 해상분은 계산기(84류)·전자악기(92류)가 대부분이고 시계(91류)는 누적 건수의 약 14%
- citizen.csv ← https://www.importyeti.com/company/citizen-watch-of-america (2018-01) — 시티즌 미국 법인. 해상분은 시계 상자·진열대·포장재가 많음. 2019-08~2020-03, 2025-05 톤·TEU에 잘못 적힌 큰 값이 섞여 있음(페이지 값 그대로 둠)
- seiko.csv ← https://www.importyeti.com/company/seiko-watch-of-america (2018-01) — 세이코 미국 법인. 시계는 항공으로 들여와 해상 선적이 2018년 이후 3건뿐(거의 0)
  - 세 회사 페이지엔 시계만 나눈 월별 값·박스(상자) 수 월별 값이 없음. 품목(HS)별은 누적 합계만, 공급사별은 분기 값만, 상자 수는 최근 선적 50건에만 있음

## 값 뽑는 코드 (크롬 javascript_tool, 페이지가 다 뜬 뒤)
월별 값은 "data":{"01/MM/YYYY":{"shipments" 로 시작하는 덩어리(2026-12 기준, 앞에 "databaseUpdated" 가 붙음).

    const all=[...document.scripts].map(s=>s.textContent).join('\n').replace(/\\"/g,'"');const i=all.search(/"data":\{"\d\d\/\d\d\/\d{4}":\{"shipments"/);const j=i+7;let d=0,k=j;for(;k<all.length;k++){if(all[k]=='{')d++;else if(all[k]=='}'){d--;if(d==0)break}}const D=JSON.parse(all.slice(j,k+1));window.__ser=Object.entries(D).map(([dt,v])=>[dt.slice(6)+'-'+dt.slice(3,5),v.shipments,v.teu,Math.round(v.weight/1000)]).sort();window.__ser.length

- 결과는 `window.__ser.slice(0,55).map(r=>r.join(' ')).join('\n')` 처럼 55줄씩 나눠 받음(한 번에 1,000자까지만 보임). 쉼표·세미콜론으로 이으면 크롬 확장이 쿠키 값으로 보고 막음 — 띄어쓰기·줄바꿈으로.
- 페이지 스크립트의 "requestLimitRemaining" 이 비로그인 남은 조회 수. 0이 되면 로그인하라는 화면이 뜸(스크립트 길이 3만 자 안팎).
