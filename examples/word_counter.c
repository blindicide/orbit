/* Volatile word state keeps 16-bit memory operations in the compiled code. */
static volatile unsigned short counter = 65520;

__attribute__((noreturn)) void _start(void)
{
    unsigned iterations = 35;
    __asm__ volatile ("" : "+r" (iterations));
    for (unsigned i = 0; i < iterations; ++i)
        counter += 3;
    unsigned short result = counter;
    __asm__ volatile ("syscall" : : "a" (1ul), "D" (1ul), "S" (&result), "d" (2ul)
                      : "rcx", "r11", "memory");
    __asm__ volatile ("syscall" : : "a" (60ul), "D" ((unsigned long)(result != 89))
                      : "rcx", "r11", "memory");
    __builtin_unreachable();
}
