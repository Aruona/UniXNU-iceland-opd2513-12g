/*
 * IcelandChainloader.efi
 *
 * PE32+ AArch64 EFI chainloader bridging gbl_root_canoe (BDS.efi / GuiMenu.efi)
 * to UniXNU/uefi-iceland (Mu-Silicium SILICIUM_UEFI.fd + UNXNFAT1 payload).
 *
 * Safe by default:
 *   - Never writes to UFS/GPT/efisp/Ubuntu partitions.
 *   - Holding Volume Down / Esc / 'b' returns immediately to GuiMenu.efi.
 *   - Missing or invalid macOS images print diagnostics and return to GuiMenu.efi.
 *   - Verifies target FD_BASE, MAILBOX, COOKIE, and payload_pa reside in the
 *     UEFI memory map and never overlap the trampoline page before ExitBootServices.
 */

#include "efi_minimal.h"

#define DEFAULT_FD_BASE       0xC6900000ULL
#define DEFAULT_FD_SIZE       0x00300000ULL
#define DEFAULT_MAILBOX_ADDR  0xA70FF000ULL /* UniXNU/UniXNU main */
#define DEFAULT_MAILBOX_ADDR2 0x819F0000ULL /* UniXNU 46e7331 overlay compat */
#define MAILBOX_MAGIC         0x314B44524E584E55ULL /* "UNXNRDK1" */
#define KERNEL_RESV_START    0xC7800000ULL
#define KERNEL_RESV_END      0xD7800000ULL
#define DEFAULT_PAYLOAD_ADDR 0xCB000000ULL /* 200 MiB fits cleanly up to 0xD7800000 */
#define MAX_PAYLOAD_BYTES    (256ULL * 1024ULL * 1024ULL)
#define MIN_UNXNFAT1_BYTES   24ULL

#define SCAN_ESC   0x0017
#define SCAN_DOWN  0x0002

extern UINT8 iceland_trampoline_start[];
extern UINT8 iceland_trampoline_end[];

typedef void (*TRAMPOLINE_FN)(HANDOFF_ARGS *args);

static EFI_GUID gLoadedImageGuid = {
    0x5B1B31A1, 0x9562, 0x11d2, { 0x8E, 0x3F, 0x00, 0xA0, 0xC9, 0x69, 0x72, 0x3B }
};
static EFI_GUID gSimpleFsGuid = {
    0x0964e5b22, 0x6459, 0x11d2, { 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b }
};
static EFI_GUID gFileInfoGuid = {
    0x09576e92, 0x6d3f, 0x11d2, { 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b }
};

/* Minimal valid Flattened Device Tree (FDT v17, 72 B) passed in x0 so UniXNURamDiskDxe
 * passes fdt_check_header(x0) before reading the UNXNRDK1 mailbox at 0xA70FF000. */
static const UINT8 gMinimalFdt[72] __attribute__((aligned(8))) = {
    /* +0x00 magic = 0xD00DFEED */            0xD0, 0x0D, 0xFE, 0xED,
    /* +0x04 totalsize = 72 (0x48) */         0x00, 0x00, 0x00, 0x48,
    /* +0x08 off_dt_struct = 56 (0x38) */     0x00, 0x00, 0x00, 0x38,
    /* +0x0C off_dt_strings = 72 (0x48) */    0x00, 0x00, 0x00, 0x48,
    /* +0x10 off_mem_rsvmap = 40 (0x28) */    0x00, 0x00, 0x00, 0x28,
    /* +0x14 version = 17 (0x11) */           0x00, 0x00, 0x00, 0x11,
    /* +0x18 last_comp_version = 16 (0x10) */ 0x00, 0x00, 0x00, 0x10,
    /* +0x1C boot_cpuid_phys = 0 */           0x00, 0x00, 0x00, 0x00,
    /* +0x20 size_dt_strings = 0 */           0x00, 0x00, 0x00, 0x00,
    /* +0x24 size_dt_struct = 16 (0x10) */    0x00, 0x00, 0x00, 0x10,
    /* +0x28 mem_rsvmap terminator (16 B) */  0,0,0,0, 0,0,0,0, 0,0,0,0, 0,0,0,0,
    /* +0x38 FDT_BEGIN_NODE (1) */            0x00, 0x00, 0x00, 0x01,
    /* +0x3C root name "" (4 B) */            0x00, 0x00, 0x00, 0x00,
    /* +0x40 FDT_END_NODE (2) */              0x00, 0x00, 0x00, 0x02,
    /* +0x44 FDT_END (9) */                   0x00, 0x00, 0x00, 0x09,
};

static EFI_SYSTEM_TABLE *gST = NULL;
static EFI_BOOT_SERVICES *gBS = NULL;
static HANDOFF_ARGS gHandoffArgs __attribute__((aligned(64)));

/* ---------- Minimal freestanding helpers (no libc / no SIMD) ---------- */

static void mem_zero(void *dst, UINTN n) {
    UINT8 *d = (UINT8 *)dst;
    for (UINTN i = 0; i < n; i++) d[i] = 0;
}

static void dcache_clean_range(UINT64 start, UINT64 size, UINT64 dline) {
    if (size == 0) return;
    UINT64 a = start & ~(dline - 1ULL);
    UINT64 end = start + size;
    while (a < end) {
        __asm__ volatile("dc cvac, %0" :: "r"(a) : "memory");
        a += dline;
    }
}

static int mem_eq(const void *a, const void *b, UINTN n) {
    const UINT8 *p = (const UINT8 *)a;
    const UINT8 *q = (const UINT8 *)b;
    for (UINTN i = 0; i < n; i++) {
        if (p[i] != q[i]) return 0;
    }
    return 1;
}

static UINT64 read_le64(const UINT8 *p) {
    UINT64 v = 0;
    for (int i = 7; i >= 0; i--) v = (v << 8) | p[i];
    return v;
}

static UINT32 read_le32(const UINT8 *p) {
    return (UINT32)p[0] | ((UINT32)p[1] << 8) | ((UINT32)p[2] << 16) | ((UINT32)p[3] << 24);
}

static UINT64 align_up(UINT64 v, UINT64 a) {
    return (v + a - 1ULL) & ~(a - 1ULL);
}

static int ranges_overlap(UINT64 a_start, UINT64 a_size, UINT64 b_start, UINT64 b_size) {
    if (a_size == 0 || b_size == 0) return 0;
    UINT64 a_end = a_start + a_size;
    UINT64 b_end = b_start + b_size;
    return (a_start < b_end) && (b_start < a_end);
}

static void print_s(const CHAR16 *s) {
    if (gST && gST->ConOut && gST->ConOut->OutputString) {
        gST->ConOut->OutputString(gST->ConOut, (CHAR16 *)s);
    }
}

static void print_hex64(UINT64 v) {
    static const CHAR16 hex[] = u"0123456789ABCDEF";
    CHAR16 buf[19];
    buf[0] = u'0';
    buf[1] = u'x';
    for (int i = 0; i < 16; i++) {
        buf[2 + i] = hex[(v >> ((15 - i) * 4)) & 0xFULL];
    }
    buf[18] = 0;
    print_s(buf);
}

static void print_nl(void) {
    print_s(u"\r\n");
}

static void print_kv_hex(const CHAR16 *label, UINT64 val) {
    print_s(label);
    print_hex64(val);
    print_nl();
}

static void wait_key_or_delay(UINTN seconds) {
    EFI_INPUT_KEY key;
    if (!gBS || !gBS->Stall) return;
    for (UINTN i = 0; i < seconds * 10; i++) {
        if (gST && gST->ConIn && gST->ConIn->ReadKeyStroke) {
            if (!EFI_ERROR(gST->ConIn->ReadKeyStroke(gST->ConIn, &key))) {
                return;
            }
        }
        gBS->Stall(100000); /* 100 ms */
    }
}

static int check_abort_key(UINTN wait_ms) {
    EFI_INPUT_KEY key;
    UINTN loops = wait_ms / 50;
    if (loops == 0) loops = 1;
    for (UINTN i = 0; i < loops; i++) {
        if (gST && gST->ConIn && gST->ConIn->ReadKeyStroke) {
            if (!EFI_ERROR(gST->ConIn->ReadKeyStroke(gST->ConIn, &key))) {
                if (key.ScanCode == SCAN_ESC || key.ScanCode == SCAN_DOWN ||
                    key.UnicodeChar == u'b' || key.UnicodeChar == u'B' ||
                    key.UnicodeChar == u'q' || key.UnicodeChar == u'Q') {
                    return 1;
                }
            }
        }
        if (i + 1 < loops && gBS && gBS->Stall) {
            gBS->Stall(50000);
        }
    }
    return 0;
}

static int ascii_starts_with(const UINT8 *s, UINTN len, const char *prefix) {
    UINTN i = 0;
    while (prefix[i]) {
        if (i >= len || s[i] != (UINT8)prefix[i]) return 0;
        i++;
    }
    return 1;
}

static int parse_u64_hex_or_dec(const UINT8 *s, UINTN len, UINT64 *out) {
    UINTN i = 0;
    while (i < len && (s[i] == ' ' || s[i] == '\t')) i++;
    if (i >= len) return 0;
    UINT64 base = 10;
    if (i + 2 <= len && s[i] == '0' && (s[i + 1] == 'x' || s[i + 1] == 'X')) {
        base = 16;
        i += 2;
    }
    UINT64 v = 0;
    int digits = 0;
    while (i < len) {
        UINT8 c = s[i];
        UINT64 d;
        if (c >= '0' && c <= '9') d = (UINT64)(c - '0');
        else if (base == 16 && c >= 'a' && c <= 'f') d = (UINT64)(c - 'a' + 10);
        else if (base == 16 && c >= 'A' && c <= 'F') d = (UINT64)(c - 'A' + 10);
        else break;
        v = v * base + d;
        digits = 1;
        i++;
    }
    if (!digits) return 0;
    *out = v;
    return 1;
}

static EFI_STATUS read_file_alloc(EFI_FILE_PROTOCOL *root, CHAR16 *path, UINT8 **out_buf, UINT64 *out_size, UINTN max_bytes) {
    EFI_FILE_PROTOCOL *file = NULL;
    EFI_STATUS st = root->Open(root, &file, path, EFI_FILE_MODE_READ, 0);
    if (EFI_ERROR(st) || !file) return EFI_NOT_FOUND;

    UINT8 info_buf[sizeof(EFI_FILE_INFO) + 128];
    UINTN info_sz = sizeof(info_buf);
    st = file->GetInfo(file, &gFileInfoGuid, &info_sz, info_buf);
    if (EFI_ERROR(st)) {
        file->Close(file);
        return st;
    }
    UINT64 fsz = ((EFI_FILE_INFO *)info_buf)->FileSize;
    if (fsz == 0 || fsz > (UINT64)max_bytes) {
        file->Close(file);
        return EFI_INVALID_PARAMETER;
    }

    UINTN pages = (UINTN)((fsz + 4095ULL) / 4096ULL);
    EFI_PHYSICAL_ADDRESS addr = 0;
    st = gBS->AllocatePages(AllocateAnyPages, EfiLoaderData, pages, &addr);
    if (EFI_ERROR(st) || addr == 0) {
        file->Close(file);
        return st ? st : EFI_LOAD_ERROR;
    }

    UINTN offset = 0;
    while (offset < (UINTN)fsz) {
        UINTN chunk = (UINTN)fsz - offset;
        if (chunk > (16U * 1024U * 1024U)) chunk = (16U * 1024U * 1024U);
        UINTN got = chunk;
        st = file->Read(file, &got, (UINT8 *)(UINTN)addr + offset);
        if (EFI_ERROR(st) || got == 0) {
            gBS->FreePages(addr, pages);
            file->Close(file);
            return EFI_ERROR(st) ? st : EFI_LOAD_ERROR;
        }
        offset += got;
    }

    file->Close(file);
    *out_buf = (UINT8 *)(UINTN)addr;
    *out_size = fsz;
    return EFI_SUCCESS;
}

static void parse_optional_cfg(EFI_FILE_PROTOCOL *root, CHAR16 *cfg_path, UINT64 *fd_base, UINT64 *payload_addr, UINT64 *mailbox_addr) {
    UINT8 *buf = NULL;
    UINT64 sz = 0;
    if (EFI_ERROR(read_file_alloc(root, cfg_path, &buf, &sz, 16384))) return;

    UINTN pos = 0;
    while (pos < (UINTN)sz) {
        UINTN end = pos;
        while (end < (UINTN)sz && buf[end] != '\n' && buf[end] != '\r') end++;
        const UINT8 *line = buf + pos;
        UINTN len = end - pos;
        while (len > 0 && (line[0] == ' ' || line[0] == '\t')) { line++; len--; }
        if (len > 0 && line[0] != '#') {
            UINT64 v = 0;
            if (ascii_starts_with(line, len, "fd_base=") && parse_u64_hex_or_dec(line + 8, len - 8, &v) && (v & 0xFFFULL) == 0) {
                *fd_base = v;
            } else if (ascii_starts_with(line, len, "payload_addr=") && parse_u64_hex_or_dec(line + 13, len - 13, &v) && (v & 0xFFFULL) == 0) {
                *payload_addr = v;
            } else if (ascii_starts_with(line, len, "mailbox_addr=") && parse_u64_hex_or_dec(line + 13, len - 13, &v) && (v & 7ULL) == 0) {
                *mailbox_addr = v;
            }
        }
        pos = end + 1;
    }
    gBS->FreePages((EFI_PHYSICAL_ADDRESS)(UINTN)buf, (UINTN)((sz + 4095ULL) / 4096ULL));
}

static int valid_fv_header(const UINT8 *p, UINT64 sz) {
    if (sz < 0x48 || sz > DEFAULT_FD_SIZE) return 0;
    if (!mem_eq(p + 0x28, "_FVH", 4)) return 0;
    /* EFI_FIRMWARE_VOLUME_HEADER.FvLength at +0x20 (LE64), HeaderLength at +0x30 (LE16) */
    UINT64 fv_len = read_le64(p + 0x20);
    UINT32 hdr_len = read_le32(p + 0x30) & 0xFFFFU;
    return (fv_len >= 0x48 && fv_len <= sz && hdr_len >= 0x48 && hdr_len <= fv_len);
}

static int valid_unxnfat1(const UINT8 *p, UINT64 sz) {
    if (sz < MIN_UNXNFAT1_BYTES || sz > MAX_PAYLOAD_BYTES) return 0;
    return mem_eq(p, "UNXNFAT1", 8);
}

typedef struct {
    UINT8  *fd_buf;
    UINT64  fd_size;
    UINT8  *pay_buf;
    UINT64  pay_size;
    UINT64  fd_base;
    UINT64  pay_addr;
    UINT64  mailbox_addr;
    UINT64  mailbox_addr2;
    int     found;
} LOAD_STATE;

static int try_load_from_volume(EFI_FILE_PROTOCOL *root, const CHAR16 *prefix, LOAD_STATE *ls) {
    CHAR16 p_cfg[64], p_bundle[64], p_fd[64], p_pay[64], p_pay2[64];
    /* Build paths: prefix + filename */
    const CHAR16 *names[5] = {
        u"chainload.cfg",
        u"unixnu-boot.bin",
        u"SILICIUM_UEFI.fd",
        u"payload.packed",
        u"payload.img"
    };
    CHAR16 *dsts[5] = { p_cfg, p_bundle, p_fd, p_pay, p_pay2 };
    for (int k = 0; k < 5; k++) {
        int i = 0;
        while (prefix[i] && i < 32) { dsts[k][i] = prefix[i]; i++; }
        int j = 0;
        while (names[k][j] && i < 63) { dsts[k][i++] = names[k][j++]; }
        dsts[k][i] = 0;
    }

    parse_optional_cfg(root, p_cfg, &ls->fd_base, &ls->pay_addr, &ls->mailbox_addr);

    /* Option A: combined unixnu-boot.bin (FD [0x300000] + optional UNXNFAT1, OR BootShim Image + FD + UNXNFAT1) */
    UINT8 *b = NULL;
    UINT64 bsz = 0;
    if (!EFI_ERROR(read_file_alloc(root, p_bundle, &b, &bsz, (UINTN)(DEFAULT_FD_SIZE + MAX_PAYLOAD_BYTES + 0x10000ULL)))) {
        UINT64 fd_off = 0;
        if (bsz >= 0x40 && mem_eq(b + 0x38, "ARM\x64", 4)) {
            /* Locate _FVH immediately after BootShim header (typically offset 0x400..0x2000) */
            for (UINT64 off = 0x40; off + 0x48 <= bsz && off <= 0x10000ULL; off += 0x10) {
                if (mem_eq(b + off + 0x28, "_FVH", 4)) {
                    fd_off = off;
                    break;
                }
            }
        }
        if (bsz >= fd_off + DEFAULT_FD_SIZE && valid_fv_header(b + fd_off, DEFAULT_FD_SIZE)) {
            ls->fd_buf = b + fd_off;
            ls->fd_size = DEFAULT_FD_SIZE;
            UINT64 pay_off = fd_off + DEFAULT_FD_SIZE;
            if (bsz >= pay_off + MIN_UNXNFAT1_BYTES && valid_unxnfat1(b + pay_off, bsz - pay_off)) {
                ls->pay_buf = b + pay_off;
                ls->pay_size = bsz - pay_off;
            } else {
                ls->pay_buf = NULL;
                ls->pay_size = 0;
            }
            print_s(u"[CHAIN] Loaded bundle: ");
            print_s(p_bundle);
            print_nl();
            ls->found = 1;
            return 1;
        }
        gBS->FreePages((EFI_PHYSICAL_ADDRESS)(UINTN)b, (UINTN)((bsz + 4095ULL) / 4096ULL));
        print_s(u"[CHAIN] Invalid bundle header: ");
        print_s(p_bundle);
        print_nl();
    }

    /* Option B: standalone SILICIUM_UEFI.fd + optional payload.packed / payload.img */
    UINT8 *fd = NULL;
    UINT64 fdsz = 0;
    if (!EFI_ERROR(read_file_alloc(root, p_fd, &fd, &fdsz, (UINTN)DEFAULT_FD_SIZE))) {
        if (valid_fv_header(fd, fdsz)) {
            ls->fd_buf = fd;
            ls->fd_size = fdsz;
            print_s(u"[CHAIN] Loaded FD: ");
            print_s(p_fd);
            print_nl();

            UINT8 *py = NULL;
            UINT64 pysz = 0;
            if (!EFI_ERROR(read_file_alloc(root, p_pay, &py, &pysz, (UINTN)MAX_PAYLOAD_BYTES)) && valid_unxnfat1(py, pysz)) {
                ls->pay_buf = py;
                ls->pay_size = pysz;
                print_s(u"[CHAIN] Loaded payload: ");
                print_s(p_pay);
                print_nl();
            } else {
                if (py) gBS->FreePages((EFI_PHYSICAL_ADDRESS)(UINTN)py, (UINTN)((pysz + 4095ULL) / 4096ULL));
                py = NULL; pysz = 0;
                if (!EFI_ERROR(read_file_alloc(root, p_pay2, &py, &pysz, (UINTN)MAX_PAYLOAD_BYTES)) && valid_unxnfat1(py, pysz)) {
                    ls->pay_buf = py;
                    ls->pay_size = pysz;
                    print_s(u"[CHAIN] Loaded payload: ");
                    print_s(p_pay2);
                    print_nl();
                } else if (py) {
                    gBS->FreePages((EFI_PHYSICAL_ADDRESS)(UINTN)py, (UINTN)((pysz + 4095ULL) / 4096ULL));
                }
            }
            ls->found = 1;
            return 1;
        }
        gBS->FreePages((EFI_PHYSICAL_ADDRESS)(UINTN)fd, (UINTN)((fdsz + 4095ULL) / 4096ULL));
    }

    return 0;
}

static int addr_in_memory_map(const UINT8 *mmap, UINTN mmap_size, UINTN desc_size, UINT64 addr, UINT64 len) {
    if (len == 0) return 1;
    UINT64 end = addr + len;
    if (end < addr) return 0;
    for (UINTN off = 0; off + desc_size <= mmap_size; off += desc_size) {
        const EFI_MEMORY_DESCRIPTOR *d = (const EFI_MEMORY_DESCRIPTOR *)(mmap + off);
        if (d->NumberOfPages == 0) continue;
        /* Reject MMIO/IO port spaces */
        if (d->Type == EfiMemoryMappedIO || d->Type == EfiMemoryMappedIOPortSpace) continue;
        UINT64 rs = d->PhysicalStart;
        UINT64 re = rs + d->NumberOfPages * 4096ULL;
        if (addr >= rs && end <= re) return 1;
    }
    return 0;
}

EFI_STATUS EFIAPI efi_main(IN EFI_HANDLE ImageHandle, IN EFI_SYSTEM_TABLE *SystemTable) {
    gST = SystemTable;
    gBS = SystemTable->BootServices;

    if (gBS && gBS->SetWatchdogTimer) {
        gBS->SetWatchdogTimer(0, 0, 0, NULL);
    }

    print_nl();
    print_s(u"============================================================\r\n");
    print_s(u" IcelandChainloader v1.3 (OPD2513 12GB / gbl_root_canoe)\r\n");
    print_s(u" Chainload: ABL/GuiMenu -> SILICIUM_UEFI.fd -> UniXNU macOS\r\n");
    print_s(u" Hold [VolDown / Esc / B] within 1.5s to return to menu.\r\n");
    print_s(u"============================================================\r\n");

    if (check_abort_key(1500)) {
        print_s(u"[CHAIN] Aborted by user, returning to boot menu.\r\n");
        return EFI_ABORTED;
    }

    UINT64 current_el = 0;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(current_el));
    current_el = (current_el >> 2) & 3ULL;
    print_kv_hex(u"[CHAIN] CurrentEL: ", current_el);

    LOAD_STATE ls;
    mem_zero(&ls, sizeof(ls));
    ls.fd_base = DEFAULT_FD_BASE;
    ls.pay_addr = DEFAULT_PAYLOAD_ADDR;
    ls.mailbox_addr = DEFAULT_MAILBOX_ADDR;
    ls.mailbox_addr2 = DEFAULT_MAILBOX_ADDR2;

    /* 1. Try the same filesystem volume from which this EFI was loaded (e.g., persist/efisp/) */
    EFI_LOADED_IMAGE_PROTOCOL *li = NULL;
    if (!EFI_ERROR(gBS->HandleProtocol(ImageHandle, &gLoadedImageGuid, (VOID **)&li)) && li && li->DeviceHandle) {
        EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *sfs = NULL;
        if (!EFI_ERROR(gBS->HandleProtocol(li->DeviceHandle, &gSimpleFsGuid, (VOID **)&sfs)) && sfs) {
            EFI_FILE_PROTOCOL *root = NULL;
            if (!EFI_ERROR(sfs->OpenVolume(sfs, &root)) && root) {
                if (!try_load_from_volume(root, u"\\efisp\\macos\\", &ls)) {
                    try_load_from_volume(root, u"\\EFI\\UniXNU\\", &ls);
                }
                root->Close(root);
            }
        }
    }

    /* 2. Fallback: scan every SimpleFileSystem handle (e.g., sda20 ESP FAT32) */
    if (!ls.found) {
        UINTN nhandles = 0;
        EFI_HANDLE *handles = NULL;
        if (!EFI_ERROR(gBS->LocateHandleBuffer(ByProtocol, &gSimpleFsGuid, NULL, &nhandles, &handles)) && handles) {
            for (UINTN i = 0; i < nhandles && !ls.found; i++) {
                EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *sfs = NULL;
                if (EFI_ERROR(gBS->HandleProtocol(handles[i], &gSimpleFsGuid, (VOID **)&sfs)) || !sfs) continue;
                EFI_FILE_PROTOCOL *root = NULL;
                if (EFI_ERROR(sfs->OpenVolume(sfs, &root)) || !root) continue;
                if (!try_load_from_volume(root, u"\\EFI\\UniXNU\\", &ls)) {
                    try_load_from_volume(root, u"\\efisp\\macos\\", &ls);
                }
                root->Close(root);
            }
            gBS->FreePool(handles);
        }
    }

    if (!ls.found) {
        print_s(u"[CHAIN] No valid UniXNU UEFI image found.\r\n");
        print_s(u"[CHAIN] Checked paths:\r\n");
        print_s(u"  - \\efisp\\macos\\unixnu-boot.bin\r\n");
        print_s(u"  - \\efisp\\macos\\SILICIUM_UEFI.fd (+ payload.packed / payload.img)\r\n");
        print_s(u"  - \\EFI\\UniXNU\\unixnu-boot.bin\r\n");
        print_s(u"  - \\EFI\\UniXNU\\SILICIUM_UEFI.fd (+ payload.packed / payload.img)\r\n");
        print_s(u"[CHAIN] Returning to boot menu in 4s...\r\n");
        wait_key_or_delay(4);
        return EFI_NOT_FOUND;
    }

    /* Choose safe payload target inside MemoryMapLib Kernel Reserv [0xC7800000, 0xD7800000) */
    if (ls.pay_size > 0) {
        UINT64 aligned_sz = align_up(ls.pay_size, 4096ULL);
        if (ls.pay_addr + aligned_sz > KERNEL_RESV_END) {
            if (aligned_sz <= (KERNEL_RESV_END - KERNEL_RESV_START)) {
                ls.pay_addr = KERNEL_RESV_END - aligned_sz;
            }
        }
    } else {
        ls.pay_addr = 0;
    }

    UINT64 cookie_addr = ls.fd_base + ls.fd_size;
    print_kv_hex(u"[CHAIN] FD src      : ", (UINT64)(UINTN)ls.fd_buf);
    print_kv_hex(u"[CHAIN] FD dst      : ", ls.fd_base);
    print_kv_hex(u"[CHAIN] FD size     : ", ls.fd_size);
    print_kv_hex(u"[CHAIN] Payload src : ", (UINT64)(UINTN)ls.pay_buf);
    print_kv_hex(u"[CHAIN] Payload dst : ", ls.pay_addr);
    print_kv_hex(u"[CHAIN] Payload size: ", ls.pay_size);
    print_kv_hex(u"[CHAIN] Mailbox 1   : ", ls.mailbox_addr);
    print_kv_hex(u"[CHAIN] Mailbox 2   : ", ls.mailbox_addr2);
    print_kv_hex(u"[CHAIN] Cookie      : ", cookie_addr);

    /* Execute the trampoline directly in place from this PE image's .text section (PXN=0) */
    UINTN tramp_len = (UINTN)(iceland_trampoline_end - iceland_trampoline_start);
    if (tramp_len == 0 || tramp_len > 3072) {
        print_s(u"[CHAIN] FATAL: unexpected trampoline size.\r\n");
        wait_key_or_delay(4);
        return EFI_LOAD_ERROR;
    }

    UINT64 tramp_addr = (UINT64)(UINTN)iceland_trampoline_start;
    UINT64 args_addr = (UINT64)(UINTN)&gHandoffArgs;
    UINT64 fdt_src_addr = (UINT64)(UINTN)gMinimalFdt;
    UINT64 fdt_dst = (ls.mailbox_addr != 0) ? (ls.mailbox_addr + 0x100ULL)
                   : (ls.mailbox_addr2 != 0 ? (ls.mailbox_addr2 + 0x100ULL) : 0ULL);

    if (ranges_overlap(tramp_addr, tramp_len, ls.fd_base, ls.fd_size + 8ULL) ||
        ranges_overlap(tramp_addr, tramp_len, ls.mailbox_addr, 32ULL) ||
        ranges_overlap(tramp_addr, tramp_len, ls.mailbox_addr2, 32ULL) ||
        ranges_overlap(tramp_addr, tramp_len, ls.pay_addr, ls.pay_size) ||
        ranges_overlap(tramp_addr, tramp_len, fdt_dst, sizeof(gMinimalFdt)) ||
        ranges_overlap(args_addr, sizeof(HANDOFF_ARGS), ls.fd_base, ls.fd_size + 8ULL) ||
        ranges_overlap(args_addr, sizeof(HANDOFF_ARGS), ls.mailbox_addr, 32ULL) ||
        ranges_overlap(args_addr, sizeof(HANDOFF_ARGS), ls.mailbox_addr2, 32ULL) ||
        ranges_overlap(args_addr, sizeof(HANDOFF_ARGS), ls.pay_addr, ls.pay_size) ||
        ranges_overlap(args_addr, sizeof(HANDOFF_ARGS), fdt_dst, sizeof(gMinimalFdt)) ||
        ranges_overlap(fdt_src_addr, sizeof(gMinimalFdt), ls.fd_base, ls.fd_size + 8ULL) ||
        ranges_overlap(fdt_src_addr, sizeof(gMinimalFdt), ls.mailbox_addr, 32ULL) ||
        ranges_overlap(fdt_src_addr, sizeof(gMinimalFdt), ls.mailbox_addr2, 32ULL) ||
        ranges_overlap(fdt_src_addr, sizeof(gMinimalFdt), ls.pay_addr, ls.pay_size) ||
        ranges_overlap(fdt_src_addr, sizeof(gMinimalFdt), fdt_dst, sizeof(gMinimalFdt))) {
        print_s(u"[CHAIN] FATAL: trampoline, args, or FDT overlaps a target window.\r\n");
        wait_key_or_delay(4);
        return EFI_LOAD_ERROR;
    }

    HANDOFF_ARGS *args = &gHandoffArgs;
    mem_zero(args, sizeof(*args));
    args->FdSrc        = (UINT64)(UINTN)ls.fd_buf;
    args->FdDst        = ls.fd_base;
    args->FdSize       = ls.fd_size;
    args->PayloadSrc   = (UINT64)(UINTN)ls.pay_buf;
    args->PayloadDst   = ls.pay_addr;
    args->PayloadSize  = ls.pay_size;
    args->MailboxAddr  = ls.mailbox_addr;
    args->MailboxAddr2 = ls.mailbox_addr2;
    args->MailboxMagic = (ls.pay_size > 0) ? MAILBOX_MAGIC : 0ULL;
    args->CookieAddr   = cookie_addr;
    args->FdtSrc       = fdt_src_addr;
    args->FdtDst       = fdt_dst;
    args->FdtSize      = sizeof(gMinimalFdt);

    UINT64 ctr = 0;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    UINT64 dline = 4ULL << ((ctr >> 16) & 0xFULL);

    /* Acquire memory map and validate target physical addresses before leaving UEFI */
    UINTN mmap_cap = 64U * 1024U;
    UINT8 *mmap_buf = NULL;
    EFI_STATUS st = gBS->AllocatePool(EfiLoaderData, mmap_cap, (VOID **)&mmap_buf);
    if (EFI_ERROR(st) || !mmap_buf) {
        print_s(u"[CHAIN] FATAL: AllocatePool(mmap) failed.\r\n");
        wait_key_or_delay(4);
        return EFI_LOAD_ERROR;
    }

    UINTN mmap_sz = mmap_cap, map_key = 0, desc_sz = 0;
    UINT32 desc_ver = 0;
    st = gBS->GetMemoryMap(&mmap_sz, (EFI_MEMORY_DESCRIPTOR *)mmap_buf, &map_key, &desc_sz, &desc_ver);
    if (EFI_ERROR(st)) {
        print_s(u"[CHAIN] FATAL: GetMemoryMap probe failed.\r\n");
        wait_key_or_delay(4);
        return st;
    }

    int ok_fd  = addr_in_memory_map(mmap_buf, mmap_sz, desc_sz, ls.fd_base, ls.fd_size + 8ULL);
    int ok_mb  = addr_in_memory_map(mmap_buf, mmap_sz, desc_sz, ls.mailbox_addr, 24ULL);
    int ok_mb2 = addr_in_memory_map(mmap_buf, mmap_sz, desc_sz, ls.mailbox_addr2, 24ULL);
    int ok_py  = addr_in_memory_map(mmap_buf, mmap_sz, desc_sz, ls.pay_addr, ls.pay_size);
    if (!ok_mb) {
        print_s(u"[CHAIN] INFO: primary mailbox 0xA70FF000 not in ABL map, skipping.\r\n");
        ls.mailbox_addr = 0;
    }
    if (!ok_mb2) {
        print_s(u"[CHAIN] INFO: compat mailbox 0x819F0000 not in ABL map, skipping.\r\n");
        ls.mailbox_addr2 = 0;
    }
    fdt_dst = (ls.mailbox_addr != 0) ? (ls.mailbox_addr + 0x100ULL)
            : (ls.mailbox_addr2 != 0 ? (ls.mailbox_addr2 + 0x100ULL) : 0ULL);
    int ok_fdt = (fdt_dst != 0) && addr_in_memory_map(mmap_buf, mmap_sz, desc_sz, fdt_dst, sizeof(gMinimalFdt));
    if (!ok_fd || (!ok_mb && !ok_mb2) || !ok_py || !ok_fdt) {
        print_s(u"[CHAIN] WARNING: target outside ABL UEFI memory map (fd/mb1/mb2/pay/fdt): ");
        print_s(ok_fd ? u"1/" : u"0/");
        print_s(ok_mb ? u"1/" : u"0/");
        print_s(ok_mb2 ? u"1/" : u"0/");
        print_s(ok_py ? u"1/" : u"0/");
        print_s(ok_fdt ? u"1\r\n" : u"0\r\n");
        print_s(u"[CHAIN] Refusing unsafe write; returning to menu in 5s.\r\n");
        gBS->FreePool(mmap_buf);
        wait_key_or_delay(5);
        return EFI_INVALID_PARAMETER;
    }

    /* Update validated mailbox and FDT addresses before jumping */
    args->MailboxAddr  = ls.mailbox_addr;
    args->MailboxAddr2 = ls.mailbox_addr2;
    args->FdtDst       = fdt_dst;
    print_kv_hex(u"[CHAIN] FDT dst     : ", fdt_dst);

    /* Clean args, trampoline, FDT, FD source, and payload source to PoC before MMU is turned off */
    dcache_clean_range(args_addr, sizeof(HANDOFF_ARGS), dline);
    dcache_clean_range(tramp_addr, tramp_len, dline);
    dcache_clean_range(fdt_src_addr, sizeof(gMinimalFdt), dline);
    dcache_clean_range((UINT64)(UINTN)ls.fd_buf, ls.fd_size, dline);
    if (ls.pay_buf && ls.pay_size > 0) {
        dcache_clean_range((UINT64)(UINTN)ls.pay_buf, ls.pay_size, dline);
    }
    __asm__ volatile("dsb sy\n\tic iallu\n\tdsb sy\n\tisb" ::: "memory");

    print_s(u"[CHAIN] Exiting BootServices and jumping to SILICIUM_UEFI.fd...\r\n");

    for (int attempt = 0; attempt < 8; attempt++) {
        mmap_sz = mmap_cap;
        st = gBS->GetMemoryMap(&mmap_sz, (EFI_MEMORY_DESCRIPTOR *)mmap_buf, &map_key, &desc_sz, &desc_ver);
        if (EFI_ERROR(st)) break;
        st = gBS->ExitBootServices(ImageHandle, map_key);
        if (!EFI_ERROR(st)) {
            ((TRAMPOLINE_FN)(UINTN)tramp_addr)(args);
            for (;;) __asm__ volatile("wfe");
        }
    }

    print_s(u"[CHAIN] FATAL: ExitBootServices failed.\r\n");
    wait_key_or_delay(4);
    return st;
}
