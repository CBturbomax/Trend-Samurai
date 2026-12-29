#define _GNU_SOURCE
// 켤 때 한 번 읽고 다시 안 쓰는 실행 파일 조각을 메모리에서 내린다(LD_PRELOAD). Railway 는 그것도 메모리로 세어 요금을 매긴다.
// 파일에서 다시 읽을 수 있는 읽기 전용 조각만 건드린다. 프로그램이 다시 쓰면 커널이 알아서 디스크에서 올린다.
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
static void *loop(void *x) {
  int every = *(int *)x;
  sleep(60);
  for (;;) { sweep(); sleep(every); }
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
