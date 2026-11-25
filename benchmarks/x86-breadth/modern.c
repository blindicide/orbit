/* Sustained SIMD/FMA workload, with exact integer-valued double arithmetic. */
#ifndef PASSES
#define PASSES 100000
#endif
#define N 4096
static double accum[N], a[N], b[N];

__attribute__((noinline, noipa))
static void update(double *restrict dst, const double *restrict x, const double *restrict y)
{
    for (unsigned i = 0; i < N; ++i)
        dst[i] += x[i] * y[i];
}

__attribute__((noreturn)) void _start(void)
{
    for (unsigned i = 0; i < N; ++i) {
        a[i] = 1 + i % 32;
        b[i] = 1 + i % 16;
    }
    for (unsigned pass = 0; pass < PASSES; ++pass)
        update(accum, a, b);
    unsigned long total = 0;
    for (unsigned i = 0; i < N; ++i)
        total += (unsigned long)accum[i];
    __asm__ volatile ("syscall" : : "a" (1ul), "D" (1ul), "S" (&total), "d" (8ul)
                      : "rcx", "r11", "memory");
    __asm__ volatile ("syscall" : : "a" (60ul), "D" (0ul) : "rcx", "r11", "memory");
    __builtin_unreachable();
}
