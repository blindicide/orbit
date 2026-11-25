/* Intentionally read outside the guest image. Run under orbit trace, not natively. */
#include <stdint.h>

__attribute__((noinline)) static uint32_t read_word(uintptr_t address)
{
    return *(volatile uint32_t *)address;
}

int main(int argc, char **argv)
{
    (void)argv;
    return (int)read_word(0x1000u + (unsigned)argc);
}
