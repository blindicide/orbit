/* Intentionally limited to the 1.0 guest profile. All results are little endian. */
.text
.global _start
_start:
#if KERNEL == 1
    /* Mix a dependent 64-bit state with alternating shift counts, including 0. */
    mov $N, %r8d
    movabs $0x123456789abcdef0, %rax
    movabs $0x9e3779b185ebca87, %r9
1:  mov %rax, %rdx
    mov %r8d, %ecx
    shr %cl, %rdx
    xor %rdx, %rax
    imul %r9, %rax
    add %r8, %rax
    sub $1, %r8d
    jne 1b
    mov %rax, output(%rip)
#elif KERNEL == 2
    /* Initialize three arrays, stream over them, then reduce the result. */
    lea a(%rip), %r8
    lea b(%rip), %r9
    lea c(%rip), %r10
    xor %ecx, %ecx
1:  mov %rcx, (%r8,%rcx,8)
    lea 7(,%rcx,2), %rax
    mov %rax, (%r9,%rcx,8)
    add $1, %ecx
    cmp $N, %ecx
    jne 1b
    xor %ecx, %ecx
2:  imul $5, %ecx, %eax
    add (%r8,%rcx,8), %rax
    imul (%r9,%rcx,8), %rax
    mov %rax, (%r10,%rcx,8)
    add $1, %ecx
    cmp $N, %ecx
    jne 2b
    xor %ecx, %ecx
    xor %eax, %eax
3:  add (%r10,%rcx,8), %rax
    add $1, %ecx
    cmp $N, %ecx
    jne 3b
    mov %rax, output(%rip)
#elif KERNEL == 3
    /* LCG input, branch-dependent bucket updates, and a final histogram. */
    mov $1, %eax
    mov $N, %r8d
    lea output(%rip), %r9
1:  imul $1664525, %eax, %eax
    add $1013904223, %eax
    mov %eax, %ecx
    shr $24, %ecx
    test $128, %cl
    jz 2f
    xor $85, %ecx
    addq $7, (%r9,%rcx,8)
    jmp 3f
2:  addq $3, (%r9,%rcx,8)
3:  sub $1, %r8d
    jne 1b
#elif KERNEL == 4
    /* Indirect calls through a table, with explicit stack frames and a selector. */
    lea dispatch(%rip), %r9
    mov $N, %r8d
    mov $123, %eax
1:  lea (%rax,%r8), %rcx
    and $3, %ecx
    call *(%r9,%rcx,8)
    sub $1, %r8d
    jne 1b
    mov %rax, output(%rip)
    jmp .Lwrite
.Lop0:
    push %rax
    mov 0(%rsp), %rdx
    lea 7(%rdx,%rdx,2), %rax
    pop %rdx
    ret
.Lop1:
    push %rax
    mov %rax, %rdx
    shr $3, %rdx
    xor %rdx, %rax
    pop %rdx
    ret
.Lop2:
    push %rax
    imul $17, %rax, %rax
    add $1, %rax
    pop %rdx
    ret
.Lop3:
    push %rax
    mov %rax, %rdx
    sar $31, %rdx
    add %rdx, %rax
    pop %rdx
    ret
    .section .rodata
dispatch: .quad .Lop0, .Lop1, .Lop2, .Lop3
    .text
#elif KERNEL == 5
    /* C = A times transpose(B), signed 16-bit input and 32-bit output. */
    lea a(%rip), %r8
    lea b(%rip), %r9
    lea output(%rip), %r10
    xor %ebx, %ebx
1:  lea (,%rbx,2), %eax
    sub $700, %eax
    lea 19(%rbx,%rbx,2), %edi
    mov %al, (%r8,%rbx,2)
    shr $8, %eax
    mov %al, 1(%r8,%rbx,2)
    mov %dil, (%r9,%rbx,2)
    shr $8, %edi
    mov %dil, 1(%r9,%rbx,2)
    add $1, %ebx
    cmp $(N*N), %ebx
    jne 1b
    xor %r11d, %r11d
2:  xor %r12d, %r12d
3:  xor %eax, %eax
    xor %ecx, %ecx
4:  movswl (%r8,%rcx,2), %edx
    movswl (%r9,%rcx,2), %edi
    imul %edi, %edx
    add %edx, %eax
    add $1, %ecx
    cmp $N, %ecx
    jne 4b
    mov %eax, (%r10)
    add $4, %r10
    add $(2*N), %r9
    add $1, %r12d
    cmp $N, %r12d
    jne 3b
    sub $(2*N*N), %r9
    add $(2*N), %r8
    add $1, %r11d
    cmp $N, %r11d
    jne 2b
#endif
.Lwrite:
    mov $1, %eax
    mov $1, %edi
    lea output(%rip), %rsi
    mov $OUTPUT_BYTES, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall

.bss
.balign 64
#if KERNEL == 2
a: .skip N*8
b: .skip N*8
c: .skip N*8
#elif KERNEL == 5
a: .skip N*N*2
b: .skip N*N*2
#endif
output: .skip OUTPUT_BYTES
.section .note.GNU-stack,"",@progbits
