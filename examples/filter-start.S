/* Entry for this example only; not a libc or a C startup contract. */
.text
.global _start
_start:
    mov (%rsp), %rdi
    lea 8(%rsp), %rsi
    call filter
    mov %eax, %edi
    mov $60, %eax
    syscall
.section .note.GNU-stack,"",@progbits
