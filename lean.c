#define _GNU_SOURCE
// 켤 때 한 번 읽고 다시 안 쓰는 실행 파일 조각을 메모리에서 내린다(LD_PRELOAD). LEAN_EVERY 초마다 한 번, 남은 여분은 30초마다. Railway 는 그것도 메모리로 세어 요금을 매긴다.
// 파일에서 다시 읽을 수 있는 읽기 전용 조각만 건드린다. 프로그램이 다시 쓰면 커널이 알아서 디스크에서 올린다.
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#ifndef MADV_PAGEOUT
#define MADV_PAGEOUT 21
#endif
static void sweep(void) {
  FILE *f = fopen("/proc/self/maps", "re");
  if (!f) return;
  char line[4352], perm[8]; unsigned long a, b, off, ino; unsigned ma, mi;
  static unsigned long r[1024][2]; int n = 0;
  while (n < 1024 && fgets(line, sizeof line, f))
    if (sscanf(line, "%lx-%lx %7s %lx %x:%x %lu", &a, &b, perm, &off, &ma, &mi, &ino) == 7 && ino && perm[1] == '-' && perm[3] == 'p') { r[n][0] = a; r[n++][1] = b; }
  fclose(f);
  for (int i = 0; i < n; i++) madvise((void *)r[i][0], r[i][1] - r[i][0], MADV_PAGEOUT);
}
// 다시 올릴 때 커널이 그 둘레까지 넉넉히 읽어 둔다(Railway 에서 40MB 넘게, 12/29). 아무도 안 쓰는 그 여분을 캐시에서 내린다 — 쓰고 있는 조각은 안 내려간다
static void trim(void) {
  FILE *f = fopen("/proc/self/maps", "re");
  if (!f) return;
  static char line[4352], was[4352]; was[0] = 0;
  while (fgets(line, sizeof line, f)) {
    char *p = strchr(line, '/');
    // 프로그램 파일(/usr 아래)만. SQLite 의 -shm 도 여기 보이는데, 이 프로그램이 그것을 열었다 닫으면 DB 잠금이 풀려 DB 가 깨질 수 있다
    if (!p || strncmp(p, "/usr/", 5)) continue;
    p[strcspn(p, "\n")] = 0;
    if (!strcmp(p, was)) continue;
    strcpy(was, p);
    int fd = open(p, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
    if (fd >= 0) { posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED); close(fd); }
  }
  fclose(f);
}
static void *loop(void *x) {
  int every = *(int *)x;
  sleep(60);
  for (int t = 0;; t += 30) { if (t >= every) t = 0; if (!t) sweep(); sleep(30); trim(); }
  return 0;
}
__attribute__((constructor)) static void start(void) {
  static int every;
  const char *s = getenv("LEAN_EVERY");
  every = s ? atoi(s) : 0;
  if (every < 30) return;
  unsetenv("LD_PRELOAD"); unsetenv("LEAN_EVERY");           // 자식 프로그램(크롬 등)에는 붙지 않는다
  pthread_attr_t at; pthread_t t; sigset_t all, old;
  pthread_attr_init(&at); pthread_attr_setstacksize(&at, 64 << 10); pthread_attr_setdetachstate(&at, PTHREAD_CREATE_DETACHED);
  sigfillset(&all); pthread_sigmask(SIG_SETMASK, &all, &old);
  pthread_create(&t, &at, loop, &every);
  pthread_sigmask(SIG_SETMASK, &old, 0);
}
