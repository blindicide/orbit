/* Freestanding: existing GCC generates x86-64; ORBIT needs no compiler backend. */
__attribute__((noreturn)) void _start(void)
{
    unsigned long count = 100;
    /* Keep the loop real, rather than letting GCC fold it to a constant. */
    __asm__ volatile ("" : "+r" (count));
    unsigned long sum = 0;
    while (count) {
        sum += count;
        count -= 1;
    }
    unsigned long status = sum == 5050 ? 0 : 1;
    __asm__ volatile ("syscall" : : "a" (60ul), "D" (status) : "rcx", "r11", "memory");
    __builtin_unreachable();
}
