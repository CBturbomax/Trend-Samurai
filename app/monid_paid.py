"""모니드 유료 도구 시험(2027-01-02 사용자 승인: 시계열 시험에 모두 합쳐 0.70달러까지).

- 여기 적힌 도구(ALLOW)만, 한 번에 적힌 값까지만(maxCost). 쓴 돈을 적어 두고 합계가 CAP 을 넘을 호출은 안 함.
- 같은 호출은 받은 답을 다시 씀(두 번 사지 않음). 화면·주소로는 부를 수 없고 JOBS 에 적은 것만 서버가 한 번 부름.
"""
import hashlib
import json
import threading
import time

import requests

from . import monid as M
from .db import q

CAP = 0.70
ALLOW = {"/ai/mentions-historical": ("dataforseo", 0.13), "/sponsors/search": ("podscan", 0.006), "/sponsors/trend": ("podscan", 0.006),
         "/demand/trends": ("jinko", 0.006), "/demand/destination-trends": ("jinko", 0.006)}
LOOK = list(ALLOW)


def _log(*a):
    print("monid유료", *a, flush=True)


def look():
    """입력·출력 형식과 잔액(돈 안 듦) → 서버 기록에만."""
    if M.get("mpaid:look"):
        return
    try:
        b = requests.get(M.BASE + "/v1/wallet/balance", headers=M._h(), timeout=40)
        _log("잔액", b.status_code, b.text[:300])
    except Exception as e:
        _log("잔액 오류", e)
    for ep in LOOK:
        r = requests.post(M.BASE + "/v1/inspect", headers=M._h(), json={"provider": ALLOW[ep][0], "endpoint": ep}, timeout=40)
        t = r.text
        for i in range(0, min(len(t), 9000), 3000):
            _log("형식", ep, r.status_code, i, t[i:i + 3000])
        time.sleep(.5)
    M.put("mpaid:look", 1)


def spent():
    return sum(c["cost"] for c in M.get("mpaid:ledger", []))


def start():
    if M.key():
        threading.Thread(target=look, daemon=True, name="monidpaid").start()
