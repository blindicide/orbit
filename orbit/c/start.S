/* Linux x86-64 entry: the incoming stack is already 16-byte aligned. */
.text
.globl _start
.type _start,@function
_start:
    mov (%rsp), %edi
    lea 8(%rsp), %rsi
    call main
    mov %eax, %edi
    mov $60, %eax
    syscall
.size _start, .-_start
.section .note.GNU-stack,"",@progbits
