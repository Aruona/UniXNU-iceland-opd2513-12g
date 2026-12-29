/*
 * Position-independent AArch64 hand-off trampoline for gbl_root_canoe -> uefi-iceland.
 *
 * Called AFTER ExitBootServices() directly from this PE image's .text section (PXN=0)
 * with x0 = pointer to gHandoffArgs (already cleaned to PoC before ExitBootServices).
 *
 * Actions:
 *   1. Mask DAIF interrupts and load HANDOFF_ARGS into x19..x27, x3..x6.
 *   2. Disable MMU, D-cache, and I-cache for current EL (EL1 or EL2) and flush TLB
 *      BEFORE writing any target DRAM (avoids XBL page-table RO/unmapped faults).
 *   3. Overlap-safe copy of packed UNXNFAT1 payload to PayloadDst (if PayloadSize != 0),
 *      guarded by 16-byte alignment check for Device-nGnRnE safety when M=0.
 *   4. Write UNXNRDK1 mailboxes (0xA70FF000 / 0x819F0000) and legacy cookie (0xC6C00000).
 *   5. Copy minimal 72-byte valid FDT v17 from FdtSrc to FdtDst (0xA70FF100) so
 *      UniXNURamDiskDxe passes fdt_check_header(x0) before reading the mailbox.
 *   6. Overlap-safe copy of SILICIUM_UEFI.fd to FdDst (0xC6900000), guarded by alignment check.
 *   7. dsb sy; ic iallu; dsb sy; isb.
 *   8. Jump to FdDst (SILICIUM_UEFI.fd reset vector) with:
 *        x0 = FdtDst (0xA70FF100)
 *        x1 = FdDst  (0xC6900000)
 *        x2 = PayloadDst (0xCB000000)
 *        x3 = 0
 */

    .text
    .align 4
    .globl iceland_trampoline_start
    .globl iceland_trampoline_end

iceland_trampoline_start:
    msr     daifset, #0xf

    /* Load HANDOFF_ARGS fields into registers (never touch stack). */
    ldp     x19, x20, [x0, #0]    /* x19=FdSrc,      x20=FdDst */
    ldr     x21,      [x0, #16]   /* x21=FdSize */
    ldp     x22, x23, [x0, #24]   /* x22=PayloadSrc, x23=PayloadDst */
    ldr     x24,      [x0, #40]   /* x24=PayloadSize */
    ldp     x25, x26, [x0, #48]   /* x25=MailboxAddr, x26=MailboxMagic */
    ldp     x27, x3,  [x0, #64]   /* x27=CookieAddr,  x3=MailboxAddr2 */
    ldp     x4,  x5,  [x0, #80]   /* x4=FdtSrc,       x5=FdtDst */
    ldr     x6,       [x0, #96]   /* x6=FdtSize */

    /* --- Disable MMU/D-cache/I-cache BEFORE touching target DRAM --- */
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
    b       .Lmmu_off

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

.Lmmu_off:
    /* --- 1. Payload copy (only if PayloadSize != 0) --- */
    cbz     x24, .Lwrite_mailbox

    cmp     x23, x22
    b.eq    .Lwrite_mailbox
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
    orr     x10, x22, x23
    orr     x10, x10, x24
    tst     x10, #15
    b.ne    .Lpay_fwd_1
.Lpay_fwd_16:
    cmp     x13, #16
    b.lo    .Lpay_fwd_1
    ldp     x14, x15, [x11], #16
    stp     x14, x15, [x12], #16
    sub     x13, x13, #16
    b       .Lpay_fwd_16
.Lpay_fwd_1:
    cbz     x13, .Lwrite_mailbox
    ldrb    w14, [x11], #1
    strb    w14, [x12], #1
    sub     x13, x13, #1
    b       .Lpay_fwd_1

.Lpay_bwd:
    add     x11, x22, x24
    add     x12, x23, x24
    mov     x13, x24
    orr     x10, x22, x23
    orr     x10, x10, x24
    tst     x10, #15
    b.ne    .Lpay_bwd_1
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
    cbz     x13, .Lwrite_mailbox
    sub     x11, x11, #1
    sub     x12, x12, #1
    ldrb    w14, [x11]
    strb    w14, [x12]
    sub     x13, x13, #1
    b       .Lpay_bwd_1

    /* --- 2. Mailboxes (0xA70FF000 / 0x819F0000) & legacy cookie (0xC6C00000) --- */
.Lwrite_mailbox:
    cbz     x25, .Lwrite_mailbox2
    str     x26, [x25, #0]        /* UNXNRDK1 magic (0 if no payload) */
    str     x23, [x25, #8]        /* payload physical address */
    str     x24, [x25, #16]       /* payload byte length */

.Lwrite_mailbox2:
    cbz     x3, .Lwrite_cookie
    str     x26, [x3, #0]         /* compat mailbox (0x819F0000) */
    str     x23, [x3, #8]
    str     x24, [x3, #16]

.Lwrite_cookie:
    cbz     x27, .Lcopy_fdt
    str     x23, [x27, #0]        /* FD_BASE + FD_SIZE legacy cookie */

    /* --- 3. Copy minimal valid FDT v17 (x4 -> x5, x6 bytes) --- */
.Lcopy_fdt:
    cbz     x5, .Lcopy_fd
    cbz     x6, .Lcopy_fd
    mov     x11, x4
    mov     x12, x5
    mov     x13, x6
    orr     x10, x4, x5
    orr     x10, x10, x6
    tst     x10, #7
    b.ne    .Lfdt_copy_1
.Lfdt_copy_8:
    cmp     x13, #8
    b.lo    .Lfdt_copy_1
    ldr     x14, [x11], #8
    str     x14, [x12], #8
    sub     x13, x13, #8
    b       .Lfdt_copy_8
.Lfdt_copy_1:
    cbz     x13, .Lcopy_fd
    ldrb    w14, [x11], #1
    strb    w14, [x12], #1
    sub     x13, x13, #1
    b       .Lfdt_copy_1

    /* --- 4. Copy SILICIUM_UEFI.fd -> FdDst (overlap-safe) --- */
.Lcopy_fd:
    cmp     x20, x19
    b.eq    .Lflush_and_jump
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
    orr     x10, x19, x20
    orr     x10, x10, x21
    tst     x10, #15
    b.ne    .Lfd_fwd_1
.Lfd_fwd_16:
    cmp     x13, #16
    b.lo    .Lfd_fwd_1
    ldp     x14, x15, [x11], #16
    stp     x14, x15, [x12], #16
    sub     x13, x13, #16
    b       .Lfd_fwd_16
.Lfd_fwd_1:
    cbz     x13, .Lflush_and_jump
    ldrb    w14, [x11], #1
    strb    w14, [x12], #1
    sub     x13, x13, #1
    b       .Lfd_fwd_1

.Lfd_bwd:
    add     x11, x19, x21
    add     x12, x20, x21
    mov     x13, x21
    orr     x10, x19, x20
    orr     x10, x10, x21
    tst     x10, #15
    b.ne    .Lfd_bwd_1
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
    cbz     x13, .Lflush_and_jump
    sub     x11, x11, #1
    sub     x12, x12, #1
    ldrb    w14, [x11]
    strb    w14, [x12]
    sub     x13, x13, #1
    b       .Lfd_bwd_1

    /* --- 5. Coherency barrier + jump to FD_BASE --- */
.Lflush_and_jump:
    dsb     sy
    ic      iallu
    dsb     sy
    isb

    mov     x0, x5                /* FdtDst (0xA70FF100) for UniXNURamDiskDxe */
    mov     x1, x20               /* FD_BASE (0xC6900000) */
    mov     x2, x23               /* payload physical address (0xCB000000) */
    mov     x3, xzr
    br      x20

    /* Should never return */
.Ldead:
    wfe
    b       .Ldead

iceland_trampoline_end:
