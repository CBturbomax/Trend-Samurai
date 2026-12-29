# 켤 때 한 번 읽고 안 쓰는 실행 파일 조각을 10분마다 메모리에서 내리는 작은 조각(lean.c, 메모리 요금)
FROM debian:bookworm-slim AS lean
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev tini
COPY lean.c /
RUN gcc -O2 -shared -fPIC -o /lean.so /lean.c -lpthread

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
# 틱톡 해시태그 통계용 브라우저(시스템 패키지의 Chromium을 그대로 씀)
RUN apt-get update && apt-get install -y --no-install-recommends chromium fonts-nanum \
    && rm -rf /var/lib/apt/lists/*
ENV KT_CHROMIUM=/usr/bin/chromium
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
RUN python -m compileall -q app
COPY static static
COPY seed seed
# DB는 /data 에 저장 → 호스팅 서비스에서 /data 에 볼륨(영구 디스크)을 붙일 것
ENV KT_DB=/data/tracker.db
# 메모리 조각 줄이기(스레드마다 메모리 덩어리를 따로 잡지 않게)
ENV MALLOC_ARENA_MAX=2
# 큰 덩어리를 쓰고 나면 바로 돌려주게(적지 않으면 glibc 가 기준을 32MB 까지 키워 쥐고 있음)
ENV MALLOC_MMAP_THRESHOLD_=131072 MALLOC_TRIM_THRESHOLD_=131072
COPY --from=lean /lean.so /usr/local/lib/lean.so
COPY --from=lean /usr/bin/tini-static /usr/local/bin/tini
# 주소(Networking)에 지정한 포트 8000 으로 고정
# tini: 크롬이 남기고 간 끝난 프로그램(좀비)을 거둠. lean.so 는 서버에만 붙고 크롬에는 안 붙음
ENTRYPOINT ["tini", "--"]
CMD ["env", "LEAN_EVERY=600", "LD_PRELOAD=/usr/local/lib/lean.so", "python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
