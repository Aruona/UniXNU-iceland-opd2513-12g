/*
 * Position-independent AArch64 hand-off trampoline for gbl_root_canoe -> uefi-iceland.
 *
 * Called AFTER ExitBootServices() with x0 = pointer to HANDOFF_ARGS in a separate
 * EfiLoaderCode page that does not overlap FD, payload, mailbox, or cookie targets.
 *
 * Actions:
 *   1. Mask DAIF interrupts.
 *   2. With caches still enabled (identity-mapped ABL UEFI environment):
 *      - Overlap-safe copy of packed UNXNFAT1 payload to PayloadDst (if PayloadSize != 0).
 *      - Clean D-cache lines for PayloadDst..PayloadDst+PayloadSize to PoC.
 *      - Write UNXNRDK1 mailbox at MailboxAddr (0x819F0000) and clean cache line.
 *      - Write legacy payload cookie pointer at CookieAddr (0xC6C00000) and clean cache line.
 *      - Overlap-safe copy of SILICIUM_UEFI.fd to FdDst (0xC6900000).
 *      - Clean D-cache lines for FdDst..FdDst+FdSize to PoC.
 *   3. dsb sy; ic iallu; dsb sy.
 *   4. Disable MMU, D-cache, and I-cache for current EL (EL1 or EL2) and flush TLB.
 *   5. Jump to FdDst (SILICIUM_UEFI.fd reset vector) with x0=0, x1=FdDst, x2=PayloadDst, x3=0.
 */

    .text
    .align 4
    .globl iceland_trampoline_start
    .globl iceland_trampoline_end

iceland_trampoline_start:
    msr     daifset, #0xf

    /* Load HANDOFF_ARGS fields into callee-saved registers (never touch stack). */
    ldp     x19, x20, [x0, #0]    /* x19=FdSrc,      x20=FdDst */
    ldr     x21,      [x0, #16]   /* x21=FdSize */
    ldp     x22, x23, [x0, #24]   /* x22=PayloadSrc, x23=PayloadDst */
    ldr     x24,      [x0, #40]   /* x24=PayloadSize */
    ldp     x25, x26, [x0, #48]   /* x25=MailboxAddr, x26=MailboxMagic */
    ldp     x27, x3,  [x0, #64]   /* x27=CookieAddr,  x3=MailboxAddr2 */

    /* Compute D-cache line size from CTR_EL0.DminLine (bits 19:16). */
    mrs     x9, ctr_el0
    ubfx    x9, x9, #16, #4
    mov     x28, #4
    lsl     x28, x28, x9          /* x28 = dcache line bytes */

    /* --- 1. Payload copy + cache clean (only if PayloadSize != 0) --- */
    cbz     x24, .Lwrite_mailbox

    cmp     x23, x22
    b.eq    .Lclean_payload
    b.hi    .Lpay_check_overlap
    b       .Lpay_fwd

.Lpay_check_overlap:
    add     x10, x22, x24
    cmp     x23, x10
    b.lo    .Lpay_bwd

.Lpay_fwd:
    mov     x11, x22
    mov     x12, x23
    mov     x13, x24
.Lpay_fwd_16:
    cmp     x13, #16
    b.lo    .Lpay_fwd_1
    ldp     x14, x15, [x11], #16
    stp     x14, x15, [x12], #16
    sub     x13, x13, #16
    b       .Lpay_fwd_16
.Lpay_fwd_1:
    cbz     x13, .Lclean_payload
    ldrb    w14, [x11], #1
    strb    w14, [x12], #1
    sub     x13, x13, #1
    b       .Lpay_fwd_1

.Lpay_bwd:
    add     x11, x22, x24
    add     x12, x23, x24
    mov     x13, x24
.Lpay_bwd_16:
    cmp     x13, #16
    b.lo    .Lpay_bwd_1
    sub     x11, x11, #16
    sub     x12, x12, #16
    ldp     x14, x15, [x11]
    stp     x14, x15, [x12]
    sub     x13, x13, #16
    b       .Lpay_bwd_16
.Lpay_bwd_1:
    cbz     x13, .Lclean_payload
    sub     x11, x11, #1
    sub     x12, x12, #1
    ldrb    w14, [x11]
    strb    w14, [x12]
    sub     x13, x13, #1
    b       .Lpay_bwd_1

.Lclean_payload:
    sub     x10, x28, #1
    bic     x11, x23, x10
    add     x12, x23, x24
.Lclean_pay_loop:
    cmp     x11, x12
    b.hs    .Lwrite_mailbox
    dc      cvac, x11
    add     x11, x11, x28
    b       .Lclean_pay_loop

    /* --- 2. Mailboxes (0xA70FF000 / 0x819F0000) & legacy cookie (0xC6C00000) --- */
.Lwrite_mailbox:
    cbz     x25, .Lwrite_mailbox2
    str     x26, [x25, #0]        /* UNXNRDK1 magic (0 if no payload) */
    str     x23, [x25, #8]        /* payload physical address */
    str     x24, [x25, #16]       /* payload byte length */
    dc      cvac, x25

.Lwrite_mailbox2:
    cbz     x3, .Lwrite_cookie
    str     x26, [x3, #0]         /* compat mailbox (0x819F0000) */
    str     x23, [x3, #8]
    str     x24, [x3, #16]
    dc      cvac, x3

.Lwrite_cookie:
    cbz     x27, .Lcopy_fd
    str     x23, [x27, #0]        /* FD_BASE + FD_SIZE legacy cookie */
    dc      cvac, x27

    /* --- 3. Copy SILICIUM_UEFI.fd -> FdDst (overlap-safe) --- */
.Lcopy_fd:
    cmp     x20, x19
    b.eq    .Lclean_fd
    b.hi    .Lfd_check_overlap
    b       .Lfd_fwd

.Lfd_check_overlap:
    add     x10, x19, x21
    cmp     x20, x10
    b.lo    .Lfd_bwd

.Lfd_fwd:
    mov     x11, x19
    mov     x12, x20
    mov     x13, x21
.Lfd_fwd_16:
    cmp     x13, #16
    b.lo    .Lfd_fwd_1
    ldp     x14, x15, [x11], #16
    stp     x14, x15, [x12], #16
    sub     x13, x13, #16
    b       .Lfd_fwd_16
.Lfd_fwd_1:
    cbz     x13, .Lclean_fd
    ldrb    w14, [x11], #1
    strb    w14, [x12], #1
    sub     x13, x13, #1
    b       .Lfd_fwd_1

.Lfd_bwd:
    add     x11, x19, x21
    add     x12, x20, x21
    mov     x13, x21
.Lfd_bwd_16:
    cmp     x13, #16
    b.lo    .Lfd_bwd_1
    sub     x11, x11, #16
    sub     x12, x12, #16
    ldp     x14, x15, [x11]
    stp     x14, x15, [x12]
    sub     x13, x13, #16
    b       .Lfd_bwd_16
.Lfd_bwd_1:
    cbz     x13, .Lclean_fd
    sub     x11, x11, #1
    sub     x12, x12, #1
    ldrb    w14, [x11]
    strb    w14, [x12]
    sub     x13, x13, #1
    b       .Lfd_bwd_1

.Lclean_fd:
    sub     x10, x28, #1
    bic     x11, x20, x10
    add     x12, x20, x21
.Lclean_fd_loop:
    cmp     x11, x12
    b.hs    .Lflush_and_jump
    dc      cvac, x11
    add     x11, x11, x28
    b       .Lclean_fd_loop

    /* --- 4. Coherency barrier + disable MMU/C/I + jump to FD_BASE --- */
.Lflush_and_jump:
    dsb     sy
    ic      iallu
    dsb     sy
    isb

    mrs     x9, CurrentEL
    and     x9, x9, #0x0c
    cmp     x9, #0x08
    b.eq    .Lel2

    /* EL1 path */
    mrs     x10, sctlr_el1
    bic     x10, x10, #(1 << 0)   /* M: MMU off */
    bic     x10, x10, #(1 << 2)   /* C: D-cache off */
    bic     x10, x10, #(1 << 12)  /* I: I-cache off */
    msr     sctlr_el1, x10
    isb
    tlbi    vmalle1
    dsb     sy
    isb
    b       .Ljump

.Lel2:
    mrs     x10, sctlr_el2
    bic     x10, x10, #(1 << 0)
    bic     x10, x10, #(1 << 2)
    bic     x10, x10, #(1 << 12)
    msr     sctlr_el2, x10
    isb
    tlbi    alle2
    dsb     sy
    isb

.Ljump:
    mov     x0, xzr
    mov     x1, x20               /* FD_BASE */
    mov     x2, x23               /* payload physical address */
    mov     x3, xzr
    br      x20

    /* Should never return */
.Ldead:
    wfe
    b       .Ldead

iceland_trampoline_end:
