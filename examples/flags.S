/* Flag-heavy control: repeated readers of a single arithmetic result. */
.section .text
.global _start
_start:
    mov $100, %r12d
    mov $1, %ebx
1:
    movabs $0x7fffffffffffffff, %rax
    add %rbx, %rax
    seto flags+0(%rip)
    setno flags+1(%rip)
    setb flags+2(%rip)
    setae flags+3(%rip)
    sete flags+4(%rip)
    setne flags+5(%rip)
    setbe flags+6(%rip)
    seta flags+7(%rip)
    sets flags+8(%rip)
    setns flags+9(%rip)
    setp flags+10(%rip)
    setnp flags+11(%rip)
    setl flags+12(%rip)
    setge flags+13(%rip)
    setle flags+14(%rip)
    setg flags+15(%rip)
    sub $1, %r12d
    jne 1b
    mov $1, %eax
    mov $1, %edi
    lea flags(%rip), %rsi
    mov $16, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall

.section .data
flags: .skip 16

.section .note.GNU-stack,"",@progbits
