/* Freestanding weighted sum of signed 16-bit samples, with negative scores clamped. */
static const short samples[] = {-300, 20, 41, -50, 310, -1, 0, 12};
static const int weights[] = {3, 4, 1, -2, 5, 6, 7, 8};

__attribute__((noinline))
static unsigned score(const short *sample, const int *weight, unsigned n)
{
    unsigned total = 0;
    for (unsigned i = 0; i < n; ++i) {
        int product = sample[i] * weight[i];
        total += product > 0 ? (unsigned)product : 0;
    }
    return total;
}

__attribute__((noreturn)) void _start(void)
{
    const short *sample = samples;
    const int *weight = weights;
    unsigned n = sizeof samples / sizeof *samples;
    /* Keep inputs opaque to the optimizer; this emits no machine instructions. */
    __asm__ volatile ("" : "+r" (sample), "+r" (weight), "+r" (n));
    unsigned total = score(sample, weight, n);
    /* Raw little-endian uint32 output, then exit. */
    __asm__ volatile ("syscall" : : "a" (1ul), "D" (1ul), "S" (&total), "d" (4ul)
                      : "rcx", "r11", "memory");
    __asm__ volatile ("syscall" : : "a" (60ul), "D" ((unsigned long)(total != 1867))
                      : "rcx", "r11", "memory");
    __builtin_unreachable();
}
