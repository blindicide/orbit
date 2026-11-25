/* Read up to 65,536 signed decimal integers, separated by ASCII whitespace. */
#include "orbit.h"
#include <limits.h>

#define LIMIT 65536

static int space(int c)
{
    /* Keep the scalar lookup instead of an instruction-set-specific bit test. */
    static const volatile unsigned char table[' ' + 1] = {
        [' '] = 1, ['\t'] = 1, ['\n'] = 1, ['\v'] = 1, ['\f'] = 1, ['\r'] = 1,
    };
    return (unsigned)c <= ' ' && table[(unsigned)c];
}

/* 1: parsed a value; 0: EOF; -1: malformed or failed input. */
static int next_int(int *out)
{
    int c;
    do {
        c = orbit_getchar();
    } while (space(c));
    if (c == ORBIT_EOF)
        return 0;

    int negative = c == '-';
    if (negative || c == '+')
        c = orbit_getchar();
    if (c < '0' || c > '9')
        return -1;

    /* Accumulate negatively so INT_MIN never needs a signed negation. */
    int value = 0;
    int last_digit = negative ? 8 : 7;
    do {
        int digit = c - '0';
        if (value < INT_MIN / 10 || (value == INT_MIN / 10 && digit > last_digit))
            return -1;
        value = value * 10 - digit;
        c = orbit_getchar();
    } while (c >= '0' && c <= '9');
    if (c != ORBIT_EOF && !space(c))
        return -1;
    *out = negative ? value : 0 - value;
    return 1;
}

static int mean(long sum, int count)
{
    if (sum >= INT_MIN && sum <= INT_MAX)
        return (int)sum / count;

    /* Divide the high part first, then bring down the low 16 bits. The
       high part fits unsigned int, and count bounds the carry to 16 bits. */
    unsigned long magnitude = sum < 0 ? 0ul - (unsigned long)sum : (unsigned long)sum;
    unsigned high = (unsigned)(magnitude >> 16);
    unsigned divisor = (unsigned)count;
    unsigned low = ((high % divisor) << 16) | ((unsigned)magnitude & 0xffffu);
    unsigned result = ((high / divisor) << 16) + low / divisor;
    return (int)(sum < 0 ? 0u - result : result);
}

static int print_number(const char *label, int value)
{
    char text[12];
    char *p = text + sizeof text;
    unsigned magnitude = value < 0 ? 0u - (unsigned)value : (unsigned)value;
    *--p = '\0';
    do {
        *--p = (char)('0' + magnitude % 10);
        magnitude /= 10;
    } while (magnitude != 0);
    if (value < 0)
        *--p = '-';
    const char *end = label;
    while (*end)
        ++end;
    return orbit_write(1, label, (unsigned long)(end - label)) || puts(p);
}

int main(int argc, char **argv)
{
    (void)argc;
    (void)argv;
    int count = 0, min = INT_MAX, max = INT_MIN, n;
    long sum = 0;
    for (;;) {
        int status = next_int(&n);
        if (status == 0)
            break;
        if (status < 0 || count == LIMIT) {
            static const char error[] = "stats: invalid input or too many integers\n";
            orbit_write(2, error, sizeof error - 1);
            return 1;
        }
        if (n < min)
            min = n;
        if (n > max)
            max = n;
        sum += n;
        ++count;
    }
    if (count == 0)
        return puts("count=0") != 0;
    return print_number("count=", count) || print_number("min=", min)
        || print_number("max=", max) || print_number("avg=", mean(sum, count));
}
