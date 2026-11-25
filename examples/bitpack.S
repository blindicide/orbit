/* Split an eight-byte word into fields; pack it again with a shifting offset. */
.text
.global _start
_start:
    movabs $0x088f060504030201, %r11
    mov $100, %r10d
.Lpacket:
    mov %r11, %rbx
    mov $8, %r9d
    mov $0, %ecx
    mov $0, %r8d
.Lfield:
    mov %ebx, %eax
    and $255, %eax             /* all input fields are nonzero */
    shl %cl, %rax
    jz .Lfailure               /* the first field uses count 0 and preserves ZF */
    or %rax, %r8
    shr $8, %rbx
    add $8, %ecx
    sub $1, %r9d
    jne .Lfield
    cmp %r11, %r8
    jne .Lfailure
    sub $1, %r10d
    jne .Lpacket

    mov %r8, %rax
    shr $48, %rax
    shl $24, %eax
    sar $24, %eax              /* extract the signed 0x8f field */
    shl %eax                   /* implicit count of one */
    cmp $-226, %eax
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
message: .ascii "ORBIT: bit packing and signed extraction OK\n"
message_end:
.section .note.GNU-stack,"",@progbits
