"""One selected instruction form per tiny, independently executable Linux ELF.

Fields: name | category | required Linux CPU flags | setup | subject | observation.
Setup uses the documented guest subset. Observations place a deterministic value
in RAX (sometimes from a register class the guest does not itself support).
"""

ROWS = """
add64|Integer ALU||mov $10,%eax|add $-3,%rax|
sub8|Integer ALU||mov $0x101,%eax|sub $2,%al|
and-memory|Integer ALU||mov $15,%eax|and data(%rip),%rax|
or32|Integer ALU||mov $16,%eax|or $7,%eax|
xor-high8|Integer ALU||mov $0x1234,%eax|xor $255,%ah|
test-setcc|Integer ALU||mov $9,%eax|test $8,%eax|setz %al
cmp-cmovcc|Integer ALU||mov $5,%eax; mov $9,%ecx; cmp $5,%eax|cmovz %ecx,%eax|
adc64|Integer ALU||mov $8,%eax; cmp $9,%eax|adc $2,%rax|
sbb64|Integer ALU||mov $8,%eax; cmp $9,%eax|sbb $2,%rax|
inc64|Integer ALU||mov $5,%eax|inc %rax|
dec64|Integer ALU||mov $5,%eax|dec %rax|
neg64|Integer ALU||mov $5,%eax|neg %rax|
not64|Integer ALU||mov $5,%eax|not %rax|
add16|Integer ALU||mov $0x1234ffff,%eax|add $2,%ax|
xchg64|Integer ALU||mov $9,%ecx; mov $7,%eax|xchg %rax,%rcx|
bswap64|Integer ALU||mov $123,%eax|bswap %rax|
imul32|Multiply/divide||mov $9,%eax; mov $7,%ecx|imul %ecx,%eax|
imul64-memory|Multiply/divide||mov $9,%eax|imul data(%rip),%rax|
imul32-imm8|Multiply/divide||mov $9,%ecx|imul $-5,%ecx,%eax|
imul32-memory-imm|Multiply/divide|||imull $5,data(%rip),%eax|
mul64|Multiply/divide||mov $9,%eax; mov $7,%ecx|mul %rcx|
imul-one64|Multiply/divide||mov $9,%eax; mov $-7,%rcx|imul %rcx|
div64|Multiply/divide||mov $59,%eax; xor %edx,%edx; mov $7,%ecx|div %rcx|
idiv64|Multiply/divide||mov $-59,%rax; mov $-1,%rdx; mov $7,%ecx|idiv %rcx|
cqo|Multiply/divide||mov $-9,%rax|cqto|mov %rdx,%rax
shl-cl|Shifts/bits||mov $31,%eax; mov $65,%ecx|shl %cl,%rax|
shr-imm|Shifts/bits||mov $31,%eax|shr $3,%eax|
sar-one|Shifts/bits||mov $-31,%eax|sar %eax|
shl-memory|Shifts/bits|||shlq $3,data(%rip)|mov data(%rip),%rax
rol64|Shifts/bits||mov $6,%eax|rol $3,%rax|
ror64|Shifts/bits||mov $6,%eax|ror $3,%rax|
shld64|Shifts/bits||mov $6,%eax; mov $7,%ecx|shld $3,%rcx,%rax|
bsf64|Shifts/bits||mov $16,%ecx|bsf %rcx,%rax|
bsr64|Shifts/bits||mov $17,%ecx|bsr %rcx,%rax|
bt64|Shifts/bits||mov $17,%ecx; mov $0,%eax|bt $4,%rcx|setc %al
popcnt|Shifts/bits|popcnt|mov $123,%ecx|popcnt %rcx,%rax|
lzcnt|Shifts/bits|abm|mov $123,%ecx|lzcnt %rcx,%rax|
tzcnt|Shifts/bits|bmi1|mov $64,%ecx|tzcnt %rcx,%rax|
andn|Shifts/bits|bmi1|mov $3,%ecx; mov $15,%edx|andn %ecx,%edx,%eax|
bextr|Shifts/bits|bmi1|mov $0xcc,%ecx; mov $0x302,%edx|bextr %edx,%ecx,%eax|
pdep|Shifts/bits|bmi2|mov $13,%ecx; mov $85,%edx|pdep %edx,%ecx,%eax|
pext|Shifts/bits|bmi2|mov $7,%ecx; mov $85,%edx|pext %edx,%ecx,%eax|
mulx|Shifts/bits|bmi2|mov $4,%edx; mov $9,%ecx|mulx %rcx,%rax,%r8|
rorx|Shifts/bits|bmi2|mov $16,%ecx|rorx $4,%rcx,%rax|
adcx|Shifts/bits|adx|xor %edx,%edx; mov $4,%eax; mov $9,%ecx|adcx %rcx,%rax|
adox|Shifts/bits|adx|xor %edx,%edx; mov $4,%eax; mov $9,%ecx|adox %rcx,%rax|
lea-sib|Memory/extend||lea data(%rip),%rdx; mov $3,%ecx|lea -8(%rdx,%rcx,4),%rax|sub %rdx,%rax
load-unaligned|Memory/extend||lea data(%rip),%rdx|mov 1(%rdx),%eax|
store64|Memory/extend||mov $41,%eax|mov %rax,data(%rip)|mov data(%rip),%rax
movzx-byte|Memory/extend|||movzbl data(%rip),%eax|
movsx-word|Memory/extend|||movswq data+1(%rip),%rax|
movzx-word|Memory/extend|||movzwl data+1(%rip),%eax|
movsxd|Memory/extend|||movslq data(%rip),%rax|
movbe|Memory/extend|movbe||movbe data(%rip),%rax|
cmov-memory|Memory/extend||xor %eax,%eax|cmovz data(%rip),%rax|
rep-movsb|Strings||lea data(%rip),%rsi; lea scratch(%rip),%rdi; mov $8,%ecx|rep movsb|mov scratch(%rip),%rax
rep-stosb|Strings||lea scratch(%rip),%rdi; mov $0x55,%eax; mov $8,%ecx|rep stosb|mov scratch(%rip),%rax
jcc-near|Control||xor %eax,%eax|.byte 0x0f,0x84; .long good - . - 4|mov $6,%eax; good: add $11,%eax
call-direct|Control|||call helper|
call-indirect|Control||lea helper(%rip),%rcx|call *%rcx|
push-pop|Control||mov $9,%ecx|push %rcx|pop %rax
loop|Control||mov $2,%ecx; xor %eax,%eax|loop good|mov $6,%eax; good: add $11,%eax
endbr64|Control|||endbr64|mov $77,%eax
lock-add|Atomics/fences|||lock addq $13,data(%rip)|mov data(%rip),%rax
xadd|Atomics/fences||mov $5,%eax|lock xadd %rax,data(%rip)|
cmpxchg|Atomics/fences||mov data(%rip),%rax; mov $44,%ecx|lock cmpxchg %rcx,data(%rip)|mov data(%rip),%rax
cmpxchg16b|Atomics/fences|cx16|xor %eax,%eax; xor %edx,%edx; mov $18,%ebx; mov $7,%ecx|lock cmpxchg16b scratch(%rip)|mov scratch(%rip),%rax
mfence|Atomics/fences|||mfence|mov $17,%eax
lfence|Atomics/fences|||lfence|mov $17,%eax
sfence|Atomics/fences|||sfence|mov $17,%eax
pause|Atomics/fences|||pause|mov $17,%eax
x87-add|x87|fpu||fld1; fadd %st,%st|fistpl scratch(%rip); mov scratch(%rip),%eax
x87-sqrt|x87|fpu||fld1; fsqrt|fistpl scratch(%rip); mov scratch(%rip),%eax
mmx-paddb|MMX|mmx||movq data(%rip),%mm0; paddb %mm0,%mm0|movq %mm0,%rax; emms
sse-addps|SSE|sse||movups data(%rip),%xmm0; addps %xmm0,%xmm0|movq %xmm0,%rax
sse2-addsd|SSE|sse2||movsd fp(%rip),%xmm0; addsd %xmm0,%xmm0|movq %xmm0,%rax
sse2-paddq|SSE|sse2||movq data(%rip),%xmm0; paddq %xmm0,%xmm0|movq %xmm0,%rax
sse3-haddps|SSE|pni||movups fp(%rip),%xmm0; haddps %xmm0,%xmm0|movq %xmm0,%rax
ssse3-pshufb|SSE|ssse3||movdqu data(%rip),%xmm0; pshufb %xmm0,%xmm0|movq %xmm0,%rax
sse41-pmulld|SSE|sse4_1||movdqu data(%rip),%xmm0; pmulld %xmm0,%xmm0|movq %xmm0,%rax
sse42-crc32|SSE|sse4_2|xor %eax,%eax|crc32q data(%rip),%rax|
avx-addpd|AVX/FMA|avx||vmovupd fp(%rip),%ymm0; vaddpd %ymm0,%ymm0,%ymm0|vmovq %xmm0,%rax; vzeroupper
avx2-vpaddq|AVX/FMA|avx2||vmovdqu data(%rip),%ymm0; vpaddq %ymm0,%ymm0,%ymm0|vmovq %xmm0,%rax; vzeroupper
avx2-vpermq|AVX/FMA|avx2||vmovdqu data(%rip),%ymm0; vpermq $0x1b,%ymm0,%ymm0|vmovq %xmm0,%rax; vzeroupper
fma-vfmadd|AVX/FMA|avx fma||vmovupd fp(%rip),%ymm0; vfmadd132pd %ymm0,%ymm0,%ymm0|vmovq %xmm0,%rax; vzeroupper
f16c|AVX/FMA|avx f16c||vxorps %xmm0,%xmm0,%xmm0; vcvtps2ph $0,%xmm0,%xmm1|vmovq %xmm1,%rax
avx512-vpaddq|AVX-512|avx512f||vmovdqu64 wide(%rip),%zmm0; vpaddq %zmm0,%zmm0,%zmm0|vmovq %xmm0,%rax; vzeroupper
avx512-mask|AVX-512|avx512f|mov $1,%eax|kmovw %eax,%k1; vmovdqu64 wide(%rip),%zmm0{%k1}{z}|vmovq %xmm0,%rax; vzeroupper
avx512-vpaddb|AVX-512|avx512f avx512bw||vmovdqu8 wide(%rip),%zmm0; vpaddb %zmm0,%zmm0,%zmm0|vmovq %xmm0,%rax; vzeroupper
avx512-bf16|AVX-512|avx512f avx512_bf16||vxorps %zmm0,%zmm0,%zmm0; vcvtneps2bf16 %zmm0,%ymm1|vmovq %xmm1,%rax; vzeroupper
aesenc|Crypto ISA|aes||movdqu data(%rip),%xmm0; aesenc %xmm0,%xmm0|movq %xmm0,%rax
pclmul|Crypto ISA|pclmulqdq||movdqu data(%rip),%xmm0; pclmulqdq $0,%xmm0,%xmm0|movq %xmm0,%rax
sha256rnds2|Crypto ISA|sha_ni||pxor %xmm0,%xmm0; movdqu data(%rip),%xmm1; sha256rnds2 %xmm0,%xmm1|movq %xmm1,%rax
vaesenc|Crypto ISA|vaes avx||vmovdqu data(%rip),%ymm0; vaesenc %ymm0,%ymm0,%ymm0|vmovq %xmm0,%rax; vzeroupper
cpuid|CPU/platform||xor %eax,%eax; xor %ecx,%ecx|cpuid|test %eax,%eax; setne %al; movzbl %al,%eax
rdtsc|CPU/platform|tsc||rdtsc|mov $1,%eax
rdrand|CPU/platform|rdrand||rdrand %rax|mov $1,%eax
clflush|CPU/platform|clflush||clflush data(%rip)|mov $1,%eax
prefetch|CPU/platform|sse||prefetcht0 data(%rip)|mov $1,%eax
write-zero|Linux services||mov $1,%eax; mov $1,%edi; lea data(%rip),%rsi; xor %edx,%edx|syscall|
getpid|Linux services||mov $39,%eax|syscall|test %eax,%eax; setne %al; movzbl %al,%eax
getuid|Linux services||mov $102,%eax|syscall|xor %eax,%eax
"""

TEMPLATE = """
.text
.global _start, probe_begin, subject_begin, probe_end
_start:
{setup}
probe_begin:
{prepare}
subject_begin:
{subject}
probe_end:
{observe}
mov %rax, scratch(%rip)
mov $1,%eax
mov $1,%edi
lea scratch(%rip),%rsi
mov $8,%edx
syscall
mov $60,%eax
xor %edi,%edi
syscall
helper: mov $123,%eax; ret
.data
.balign 64
data: .quad 0x1122334455fe8015, 0x0102030405060708, 17, 123
fp: .double 2.0, 3.0, 4.0, 5.0
.balign 64
wide: .quad 11, 22, 33, 44, 55, 66, 77, 88
.balign 16
scratch: .zero 16
.section .note.GNU-stack,"",@progbits
"""
