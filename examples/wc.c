/* stdin-only byte counts, with the C locale's six whitespace characters. */
#include "orbit.h"

static int space(int c)
{
    static const volatile unsigned char table[' ' + 1] = {
        [' '] = 1, ['\t'] = 1, ['\n'] = 1, ['\v'] = 1, ['\f'] = 1, ['\r'] = 1,
    };
    return c <= ' ' && table[c];
}

static char *decimal(char *end, unsigned long value)
{
    do {
        *--end = (char)('0' + value % 10);
        value /= 10;
    } while (value);
    return end;
}

int main(int argc, char **argv)
{
    (void)argc;
    (void)argv;
    unsigned long lines = 0, words = 0, bytes = 0;
    int in_word = 0;
    for (;;) {
        int c = orbit_getchar();
        if (c == ORBIT_EOF)
            break;
        if (c == ORBIT_IO_ERROR) {
            static const char error[] = "wc: input error\n";
            orbit_write(2, error, sizeof error - 1);
            return 1;
        }
        ++bytes;
        lines += c == '\n';
        int next_in_word = !space(c);
        words += (unsigned)(next_in_word & (in_word ^ 1));
        in_word = next_in_word;
    }

    char text[3 * 21], *end = text + sizeof text;
    *--end = '\n';
    char *p = decimal(end, bytes);
    *--p = ' ';
    p = decimal(p, words);
    *--p = ' ';
    p = decimal(p, lines);
    return orbit_write(1, p, (unsigned long)(text + sizeof text - p)) != 0;
}
