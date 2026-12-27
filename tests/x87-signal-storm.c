/* Signals that land inside PC24 operations with double operands.
 *
 * When a signal arrives in translated code, Rosetta decodes that code and steps it
 * to the end of the run. An instruction it cannot decode, or a branch backwards,
 * aborts the process, so new code from the sidecar needs signals inside it.
 * Upstream's test_x87_signal_storm runs its single operations at PC64 and never
 * reaches the PC24 paths. Here one thread sends SIGUSR1 while the other repeats runs
 * of 40 operations that patch 0007 handles; every result must equal the first one.
 * Built and run by tests/test_x87_patch.py. */
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

static volatile sig_atomic_t signals, running;
static volatile unsigned long rounds;
static pthread_t worker;

static void on_signal(int number)
{
    (void)number;
    ++signals;
}

static void *send_signals(void *unused)
{
    unsigned long last = 0;
    while (running) {
        if (rounds == last) continue;
        last = rounds;
        pthread_kill(worker, SIGUSR1);
    }
    return unused;
}

static double seconds(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec * 1e-9;
}

#define TEN(x) x x x x x x x x x x
#define RUN(name, body)                                                                        \
    __attribute__((noinline)) static double name(unsigned short cw)                            \
    {                                                                                          \
        static const double a = 3.7123456789, b = 0.012345678901, c = 1.0123456789012;         \
        unsigned short saved;                                                                  \
        float narrow;                                                                          \
        double result;                                                                         \
        __asm__ volatile("fnstcw %0; fldcw %3; fldl %4; " TEN(body) "fstpl %1; fldcw %0"       \
                         : "=m"(saved), "=m"(result), "=m"(narrow)                             \
                         : "m"(cw), "m"(a), "m"(b), "m"(c)                                     \
                         : "st", "memory");                                                    \
        return result;                                                                         \
    }
RUN(sums, "faddl %5; fsubl %4; faddl %4; faddl %5; ")
RUN(products, "fmull %6; fmull %6; fmull %6; fmull %6; ")
RUN(quotients, "fdivl %6; fdivl %6; fdivl %6; fdivl %6; ")
RUN(roots, "fsqrt; faddl %4; fsqrt; faddl %5; ")
RUN(stores, "faddl %5; fsts %2; fmull %6; fsts %2; ")

int main(void)
{
    static const struct {
        const char *name;
        double (*run)(unsigned short);
    } cases[] = {{"sums", sums}, {"products", products}, {"quotients", quotients},
                 {"roots", roots}, {"stores", stores}};
    unsigned failures = 0;
    worker = pthread_self();
    signal(SIGUSR1, on_signal);
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i)
        for (unsigned rc = 0; rc < 4; ++rc) {
            const unsigned short cw = (unsigned short)(0x007f | (rc << 10));
            const double expected = cases[i].run(cw);
            unsigned long wrong = 0;
            pthread_t sender;
            signals = 0;
            running = 1;
            if (pthread_create(&sender, NULL, send_signals, NULL) != 0) return 2;
            const double start = seconds();
            /* Until enough signals arrived, however busy the machine is. */
            while (signals < 100 && seconds() - start < 10.0)
                for (unsigned n = 0; n < 64; ++n) {
                    const double got = cases[i].run(cw);
                    wrong += memcmp(&got, &expected, sizeof(got)) != 0;
                    ++rounds;
                }
            running = 0;
            pthread_join(sender, NULL);
            const int ok = wrong == 0 && signals >= 100;
            printf("%s %s RC=%u signals=%d wrong=%lu\n", ok ? "PASS" : "FAIL", cases[i].name, rc,
                   (int)signals, wrong);
            failures += !ok;
        }
    return failures != 0;
}
