"""메모리 요금 줄이기(12/29): 디스크에서 읽은 파일이 메모리에 남는 것(페이지 캐시)도 Railway 는 쓴 메모리로 쳐서 돈을 받는다.

DB(수백 MB)와 크롬 파일이 읽힌 채 남아 있었음 → 1분마다 보고 LIMIT 를 넘으면 비움(돌고 있는 프로그램이 쓰는 조각은 빼고 셈).
한 시간마다 메모리 갈래를 로그에 한 줄 남김 — 레일웨이 로그만 보고도 무엇이 늘었는지 알게.
파일 내용은 디스크에 그대로 있고, 다음에 읽을 때 디스크에서 다시 읽을 뿐.

- 누가 화면을 보고 있으면(최근 2분) DB 와 화면 자료는 그대로 둠 — 보는 동안 느려지지 않게.
- 크롬이 떠 있으면 이번엔 건너뜀.
- **DB 파일은 한 번 열어 두고 절대 닫지 않는다.** 같은 프로세스에서 닫으면 SQLite 가 걸어 둔 잠금이 풀려(POSIX 잠금) DB 가 깨질 수 있음.
"""
import ctypes
import os
import threading
import time
from pathlib import Path

from . import cache
from .config import DB_PATH

LIMIT = int(os.environ.get("KT_FILE_CACHE_MB", "12")) << 20   # 0 이면 끔
STAT = "/sys/fs/cgroup/memory.stat"
_db_fd = [None]
_bin = {"t": 0.0}   # 크롬 쪽 파일을 마지막으로 훑은 시각
last = {}   # 점검용(/api/usage)


def stat():
    """이 서버 전체의 메모리 갈래(MB): anon = 프로그램이 쓰는 것, file = 읽은 파일이 남은 것."""
    try:
        with open(STAT) as f:
            d = dict(ln.split()[:2] for ln in f if ln.strip())
        return {k: int(d[k]) for k in ("anon", "file", "file_mapped", "slab") if k in d}
    except (OSError, ValueError):
        return {}


def _browser_on(proc="/proc"):
    """크롬이 지금 떠 있는가. 끝났는데 이름만 남은 것(좀비, 상태 Z)은 세지 않는다 — 이 서버는 uvicorn 이 1번 프로세스라
    크롬이 남긴 자식을 거두지 않아 좀비가 계속 남고, 그걸 '떠 있음'으로 세면 첫 크롬 뒤로 한 번도 안 비운다(12/29 실제로 그랬음)."""
    for p in Path(proc).glob("[0-9]*/stat"):
        try:
            name, rest = p.read_text(errors="replace").split("(", 1)[1].rsplit(")", 1)
        except (OSError, IndexError, ValueError):
            continue
        if name.startswith("chrom") and "crashpad" not in name and rest.split()[:1] not in (["Z"], ["X"]):
            return True
    return False


def drop_db():
    if _db_fd[0] is None:
        _db_fd[0] = os.open(DB_PATH, os.O_RDONLY)   # 닫지 않음(위 설명)
    os.posix_fadvise(_db_fd[0], 0, 0, os.POSIX_FADV_DONTNEED)
    _drop([DB_PATH + "-wal"])   # 쓰기 기록(잠금은 -shm 과 DB 에만 걸리므로 이건 열고 닫아도 됨)


def drop_built():
    """저장해 둔 화면 자료(/data/built)."""
    _drop(cache.DIR.glob("*"))


def _drop(files):
    for f in files:
        try:
            fd = os.open(f, os.O_RDONLY)
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
        except OSError:
            pass


def drop_code():
    """켤 때 한 번 읽은 파이썬 모듈(작은 파일 수천 개)·화면 틀·씨앗 자료."""
    here = Path(__file__).resolve().parent.parent
    _drop(f for r in (Path(os.__file__).parent, here / "app", here / "static", here / "seed") for f in r.rglob("*") if f.is_file())


def trim():
    """glibc 가 풀어 둔 메모리를 운영체제에 돌려줌."""
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def tick():
    st = stat()
    if not LIMIT or st.get("file", 0) - st.get("file_mapped", 0) <= LIMIT or _browser_on():
        return False
    if time.time() - _bin["t"] > 600:   # 크롬을 쓴 쪽이 끝낼 때 스스로 비우므로(drop_cache) 여기선 가끔만 — 파일 수천 개를 훑는 일이라
        from .sources.tiktok import drop_cache
        drop_cache()
        _bin["t"] = time.time()
    if time.time() - max(list(cache._SEEN.values()), default=0) > 120:
        drop_db()
        drop_built()
    last.update(at=int(time.time()), before_mb=st["file"] >> 20, after_mb=stat().get("file", 0) >> 20)
    return True


def _loop():
    n = 0
    while True:
        time.sleep(60)
        n += 1
        try:
            if n == 3:
                drop_code()
            tick()
            if n % 5 == 0:
                trim()
            if n % 60 == 5:
                print("mem(MB):", " ".join(f"{k} {v >> 20}" for k, v in stat().items()), flush=True)
        except Exception as e:
            print("mem:", type(e).__name__, e, flush=True)


def start():
    if hasattr(os, "posix_fadvise"):
        threading.Thread(target=_loop, daemon=True, name="mem").start()
