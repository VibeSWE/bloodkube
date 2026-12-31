// Static Linux PID 1. Each byte on stdin releases exactly one more record.
#ifdef __aarch64__
.macro record offset
    mov x0, #1
    adr x1, lines+\offset
    mov x2, #2
    mov x8, #64
    svc #0
    cmp x0, #2
    b.ne error
.endm
.macro gate
    mov x0, #0
    mov x1, sp
    mov x2, #1
    mov x8, #63
    svc #0
    cmp x0, #1
    b.ne error
.endm
.macro finish status
    mov x0, #\status
    mov x8, #93
    svc #0
.endm
#elif defined(__x86_64__)
.macro record offset
    mov $1, %edi
    lea lines+\offset(%rip), %rsi
    mov $2, %edx
    mov $1, %eax
    syscall
    cmp $2, %rax
    jne error
.endm
.macro gate
    xor %edi, %edi
    mov %rsp, %rsi
    mov $1, %edx
    xor %eax, %eax
    syscall
    cmp $1, %rax
    jne error
.endm
.macro finish status
    mov $\status, %edi
    mov $60, %eax
    syscall
.endm
#else
#error unsupported target
#endif
.text
.global _start
_start:
    record 0
    gate
    record 2
    gate
    record 4
    finish 37
error:
    finish 99
lines:
    .ascii "A\nB\nC\n"
