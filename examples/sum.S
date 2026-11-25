.section .text
.global _start
_start:
    mov $100, %ecx
    xor %eax, %eax
1:
    add %ecx, %eax
    sub $1, %ecx
    jne 1b
    cmp $5050, %eax
    jne failure
    mov $1, %eax
    mov $1, %edi
    lea message(%rip), %rsi
    mov $message_end-message, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall
failure:
    mov $1, %edi
    mov $60, %eax
    syscall

.section .rodata
message:
    .ascii "ORBIT: sum(1..100) = 5050\n"
message_end:

.section .note.GNU-stack,"",@progbits
