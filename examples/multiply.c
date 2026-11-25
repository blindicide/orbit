/* Freestanding GCC example: real 32-bit IMUL, no libc or ORBIT compiler backend. */
static const char message[] = "ORBIT: weighted sum = 15150\n";

__attribute__((noreturn)) void _start(void)
{
    unsigned int count = 100;
    unsigned int factor = 3;
    unsigned int sum = 0;
    __asm__ volatile ("" : "+r" (count));
    while (count) {
        /* Hide the factor from strength reduction; the multiplication is C. */
        __asm__ volatile ("" : "+r" (factor));
        sum += count * factor;
        count -= 1;
    }
    unsigned long written;
    __asm__ volatile ("syscall" : "=a" (written)
                      : "0" (1ul), "D" (1ul), "S" (message), "d" (sizeof(message) - 1)
                      : "rcx", "r11", "memory");
    unsigned long status = sum != 15150;
    __asm__ volatile ("syscall" : : "a" (60ul), "D" (status) : "rcx", "r11", "memory");
    __builtin_unreachable();
}
