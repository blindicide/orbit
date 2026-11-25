#ifndef ORBIT_C_H
#define ORBIT_C_H

#define ORBIT_EOF (-1)
#define ORBIT_IO_ERROR (-2)

/* Buffered stdin: an unsigned byte (0..255), ORBIT_EOF, or ORBIT_IO_ERROR. */
int orbit_getchar(void);
/* Write all bytes to fd 1 or 2. Return 0 on success or -1 on error. */
int orbit_write(int fd, const void *buffer, unsigned long size);
/* Write a NUL-terminated string followed by a newline to stdout. */
int puts(const char *string);

#endif
