/* Freestanding example: argv[1] is the byte to remove from stdin. */
static unsigned char input[128], output[128];

static long io(long number, long fd, void *buffer, unsigned long size)
{
    __asm__ volatile ("syscall" : "+a" (number) : "D" (fd), "S" (buffer), "d" (size)
                      : "rcx", "r11", "memory");
    return number;
}

int filter(unsigned long argc, const unsigned char **argv)
{
    if (argc != 2 || !argv[1][0] || argv[1][1])
        return 64;
    unsigned char remove = argv[1][0];
    for (;;) {
        long count = io(0, 0, input, sizeof input);
        if (count <= 0)
            return count != 0;
        unsigned long used = 0;
        for (long i = 0; i < count; ++i) {
            unsigned char c = input[i];
            if (c != remove)
                output[used++] = c;
        }
        if (io(1, 1, output, used) != (long)used)
            return 1;
    }
}
