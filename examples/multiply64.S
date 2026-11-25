/* Exercise both immediate encodings and signed 64-bit overflow in a real loop. */
.text
.global _start
_start:
    mov $100, %ecx
    mov $-1, %rbx
    movabs $0x8000000000000000, %r9
    xor %r8d, %r8d
.Lloop:
    imul $-3, %rcx, %rax      /* signed imm8, distinct destination */
    imul $-129, %rax, %rax    /* signed imm32, in place */
    jo .Lfailure
    add %rax, %r8
    mov %r9, %rax
    imul %rbx, %rax           /* INT64_MIN * -1 overflows; low half is INT64_MIN */
    jno .Lfailure
    cmp %r9, %rax
    jne .Lfailure
    sub $1, %rcx
    jne .Lloop
    cmp $1954350, %r8
    jne .Lfailure
    mov $1, %eax
    mov $1, %edi
    lea message(%rip), %rsi
    mov $(message_end - message), %edx
    syscall
    xor %edi, %edi
    jmp .Lexit
.Lfailure:
    mov $1, %edi
.Lexit:
    mov $60, %eax
    syscall

.section .rodata
message: .ascii "ORBIT: 64-bit weighted sum = 1954350\n"
message_end:
.section .note.GNU-stack,"",@progbits
