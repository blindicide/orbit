#include "orbit.h"

static long io(long number, long fd, const void *buffer, unsigned long size)
{
    __asm__ volatile ("syscall" : "+a" (number) : "D" (fd), "S" (buffer), "d" (size)
                      : "rcx", "r11", "cc", "memory");
    return number;
}

int orbit_getchar(void)
{
    static unsigned char buffer[256];
    static unsigned long offset, used;

    if (offset == used) {
        long count;
        do {
            count = io(0, 0, buffer, sizeof buffer);
        } while (count == -4); /* EINTR on Linux */
        if (count < 0)
            return ORBIT_IO_ERROR;
        if (count == 0)
            return ORBIT_EOF;
        offset = 0;
        used = (unsigned long)count;
    }
    return buffer[offset++];
}

int orbit_write(int fd, const void *buffer, unsigned long size)
{
    const unsigned char *next = buffer;
    while (size != 0) {
        long count = io(1, fd, next, size);
        if (count == -4)
            continue;
        if (count <= 0)
            return -1;
        next += count;
        size -= (unsigned long)count;
    }
    return 0;
}

int puts(const char *string)
{
    unsigned long size = 0;
    while (string[size] != '\0')
        ++size;
    if (orbit_write(1, string, size) != 0)
        return -1;
    return orbit_write(1, "\n", 1);
}
