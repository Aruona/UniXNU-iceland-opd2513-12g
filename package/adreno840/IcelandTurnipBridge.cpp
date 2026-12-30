// SPDX-License-Identifier: MIT
// Bridge between TurnipMetal v1.1.0 kernel core and OPD2513 Adreno 840 hardware bring-up.
#ifdef ICELAND_TURNIP_METAL

#include "IcelandTurnipBridge.h"
#include "IcelandA840HwInit.h"
#define GpuPageBytes NativeAdrenoGpuPageBytes
#include "NativeAdrenoGpuContext.h"
#undef GpuPageBytes
#include "AdrenoPM4.h"
#include "GpuDevice.h"
#include "GpuUserClient.h"

#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOService.h>
#include <kern/thread.h>
#include <mach/mach_time.h>
#include <string.h>

extern "C" {
void opd2513_log_putc(char c);
extern volatile uint32_t iceland_tm_scache[4] __attribute__((weak_import));
}

namespace {

enum : uint32_t {
    kPm4IndirectBuffer = 0x3f,
    kPm4Nop = 0x10,
    kPm4WaitForIdle = 0x26,
    kPm4EventWrite7 = 0x46,
    kEventCacheFlush7 = 0x32,
    kEventCacheInvalidate7 = 0x33,
    kPm4ThreadControl = 0x17,
    kTicketMask = 255,
    kTicketCount = 256,
    kMaxSubmitWords = 4096,
};

struct BoardOps {
    volatile uint8_t *smmuVa = nullptr;
    uint64_t cb0Off = 0;
    uint32_t (*gpuRd32)(uint32_t) = nullptr;
    void (*gpuWr32)(uint32_t, uint32_t) = nullptr;
    uint64_t (*gpuRd64)(uint32_t) = nullptr;
    IOReturn (*ringSubmit)(uint32_t, const uint32_t *, size_t, uint32_t *) = nullptr;
    uint32_t (*ringCompleted)(void) = nullptr;
    bool (*isSleeping)(void) = nullptr;
    bool (*isAwake)(void) = nullptr;
    void (*notifyWork)(void) = nullptr;
    void (*logLine)(const char *) = nullptr;
};

static inline bool seqReached(uint32_t hwDone, uint32_t ticket) {
    return int32_t(hwDone - ticket) >= 0;
}

static void defaultLog(const char *line) {
    if (!line) return;
    while (*line) opd2513_log_putc(*line++);
}

// ---------- GpuWalker over SMMU CB0 ----------
struct IcelandWalkerState {
    volatile uint8_t *smmuVa = nullptr;
    uint64_t cb0Off = 0;
    IOLock *lock = nullptr;

    void waitTlbSync() {
        volatile uint32_t *cb = reinterpret_cast<volatile uint32_t *>(smmuVa + cb0Off);
        cb[0x7f0 / 4] = 0; // CBn_TLBSYNC
        __asm__ volatile("dsb sy" ::: "memory");
        for (unsigned i = 0; i < 4000; ++i) {
            if (!(cb[0x7f4 / 4] & 1u)) break; // CBn_TLBSTATUS.SACTIVE
            IODelay(1);
        }
    }

    void tlbiAll() {
        volatile uint32_t *cb = reinterpret_cast<volatile uint32_t *>(smmuVa + cb0Off);
        cb[0x618 / 4] = 0; // CBn_TLBIALL
        __asm__ volatile("dsb sy" ::: "memory");
        waitTlbSync();
    }
};

static IOReturn walkerFlush(void *ctx, uint64_t iova, uint64_t bytes) {
    auto *w = static_cast<IcelandWalkerState *>(ctx);
    if (!w || !w->smmuVa || !w->cb0Off) return kIOReturnNotReady;
    IOLockLock(w->lock);
    volatile uint32_t *cb = reinterpret_cast<volatile uint32_t *>(w->smmuVa + w->cb0Off);
    if (bytes >= (2u << 20)) {
        w->tlbiAll();
    } else {
        const uint64_t start = iova & ~UINT64_C(0xfff);
        const uint64_t end = (iova + bytes + 0xfffu) & ~UINT64_C(0xfff);
        const uint64_t asid = (uint64_t(cb[0x24 / 4]) >> 16) & 0xffffu; // TTBR0 ASID
        for (uint64_t addr = start; addr < end; addr += 0x1000u) {
            const uint64_t val = ((addr >> 12) & UINT64_C(0xfffffffffff)) | (asid << 48);
            volatile uint64_t *tlbiva = reinterpret_cast<volatile uint64_t *>(w->smmuVa + w->cb0Off + 0x600);
            *tlbiva = val;
        }
        __asm__ volatile("dsb sy" ::: "memory");
        w->waitTlbSync();
    }
    IOLockUnlock(w->lock);
    return kIOReturnSuccess;
}

static bool walkerStill(void *) { return true; }

static IOReturn walkerSettle(void *ctx) {
    auto *w = static_cast<IcelandWalkerState *>(ctx);
    if (!w || !w->smmuVa || !w->cb0Off) return kIOReturnNotReady;
    IOLockLock(w->lock);
    w->tlbiAll();
    IOLockUnlock(w->lock);
    return kIOReturnSuccess;
}

static void walkerFault(void *ctx) {
    auto *w = static_cast<IcelandWalkerState *>(ctx);
    if (!w || !w->smmuVa || !w->cb0Off) return;
    IOLockLock(w->lock);
    volatile uint32_t *cb = reinterpret_cast<volatile uint32_t *>(w->smmuVa + w->cb0Off);
    cb[0x00 / 4] &= ~1u; // Disable CBn_SCTLR.M
    __asm__ volatile("dsb sy" ::: "memory");
    IOLockUnlock(w->lock);
}

static IOReturn walkerDiscard(void *, uint64_t) {
    // Let TurnipMetal fall back cleanly to its zeroed nothing_ page for sparse holes.
    return kIOReturnUnsupported;
}

// ---------- GpuRings multiplexed over verified A840 gRing ----------
class IcelandTurnipRings final : public GpuRings {
public:
    bool init(const BoardOps *ops) {
        ops_ = ops;
        lock_ = IOLockAlloc();
        return lock_ != nullptr;
    }

    IOReturn submit(unsigned ring, uint32_t context, const GpuIb *ibs, unsigned count, uint32_t *seq) override {
        if (ring >= Count || !seq || !ops_ || !ops_->ringSubmit) return kIOReturnBadArgument;
        if (stopped_) return kIOReturnNotReady;

        IOLockLock(lock_);
        size_t w = 0;
        for (unsigned i = 0; i < count; ++i) {
            if (i && (ibs[i].flags & GpuIbBegins)) {
                if (w + 9 >= kMaxSubmitWords) break;
                AdrenoPM4Type7(kPm4WaitForIdle, 0, &words_[w++]);
                AdrenoPM4Type7(kPm4EventWrite7, 1, &words_[w++]);
                words_[w++] = kEventCacheFlush7;
                AdrenoPM4Type7(kPm4EventWrite7, 1, &words_[w++]);
                words_[w++] = kEventCacheInvalidate7;
            }
            if (w + 4 >= kMaxSubmitWords) {
                IOLockUnlock(lock_);
                return kIOReturnNoResources;
            }
            AdrenoPM4Type7(kPm4IndirectBuffer, 3, &words_[w++]);
            words_[w++] = uint32_t(ibs[i].iova);
            words_[w++] = uint32_t(ibs[i].iova >> 32);
            words_[w++] = ibs[i].dwords;
        }
        if (!count) {
            AdrenoPM4Type7(kPm4Nop, 1, &words_[w++]);
            words_[w++] = 0;
        }

        uint32_t hwFence = 0;
        const IOReturn rc = ops_->ringSubmit(context, words_, w, &hwFence);
        if (rc == kIOReturnSuccess) {
            const uint32_t laneSeq = ++laneSubmitted_[ring];
            const uint32_t head = __atomic_load_n(&ticketHead_, __ATOMIC_RELAXED);
            tickets_[head & kTicketMask] = {hwFence, laneSeq, uint8_t(ring), 1};
            __atomic_store_n(&ticketHead_, head + 1, __ATOMIC_RELEASE);
            current_ = ring;
            *seq = laneSeq;
        } else {
            const uint32_t errs = __atomic_fetch_add(&submitErrors_, 1u, __ATOMIC_RELAXED);
            if (errs < 16 && ops_->logLine) {
                char msg[96];
                snprintf(msg, sizeof msg, "[turnip] ringSubmit err #%u ring=%u words=%zu rc=0x%x\n",
                         errs + 1, ring, w, unsigned(rc));
                ops_->logLine(msg);
            }
        }
        IOLockUnlock(lock_);
        return rc;
    }

    void diag(uint32_t out[4]) const {
        out[0] = __atomic_load_n(&laneSubmitted_[0], __ATOMIC_RELAXED);
        out[1] = __atomic_load_n(&laneDone_[0], __ATOMIC_RELAXED);
        out[2] = __atomic_load_n(&laneSubmitted_[1], __ATOMIC_RELAXED);
        out[3] = __atomic_load_n(&laneDone_[1], __ATOMIC_RELAXED);
    }

    uint32_t completed(unsigned ring) const override {
        if (ring >= Count) return 0;
        return __atomic_load_n(&laneDone_[ring], __ATOMIC_ACQUIRE);
    }

    bool pollCompleted() {
        if (!ops_ || !ops_->ringCompleted) return false;
        const uint32_t hwDone = ops_->ringCompleted();
        const uint32_t startTail = __atomic_load_n(&ticketTail_, __ATOMIC_ACQUIRE);
        const uint32_t head = __atomic_load_n(&ticketHead_, __ATOMIC_ACQUIRE);
        uint32_t tail = startTail;
        bool advanced = false;
        while (tail != head) {
            const Ticket &t = tickets_[tail & kTicketMask];
            if (!t.valid) break;
            if (!seqReached(hwDone, t.hwFence)) break;
            uint32_t prev = __atomic_load_n(&laneDone_[t.lane], __ATOMIC_RELAXED);
            while (int32_t(t.laneSeq - prev) > 0) {
                if (__atomic_compare_exchange_n(&laneDone_[t.lane], &prev, t.laneSeq,
                                                false, __ATOMIC_RELEASE, __ATOMIC_RELAXED)) {
                    advanced = true;
                    break;
                }
            }
            tail++;
        }
        if (tail != startTail) {
            uint32_t oldTail = startTail;
            (void)__atomic_compare_exchange_n(&ticketTail_, &oldTail, tail,
                                              false, __ATOMIC_RELEASE, __ATOMIC_RELAXED);
        }
        return advanced;
    }

    void look() override;

    unsigned current() const override {
        return __atomic_load_n(&current_, __ATOMIC_RELAXED);
    }

    void enter(unsigned ring, uint64_t used) override {
        if (ring < Count) {
            __atomic_store_n(&used_[ring], used, __ATOMIC_RELAXED);
        }
    }

    uint64_t used(unsigned ring) const override {
        return ring < Count ? __atomic_load_n(&used_[ring], __ATOMIC_RELAXED) : 0;
    }

    void stop() override {
        stopped_ = true;
    }

    GpuTimes &switches() override { return switches_; }

private:
    struct Ticket {
        uint32_t hwFence;
        uint32_t laneSeq;
        uint8_t lane;
        uint8_t valid;
    };
    const BoardOps *ops_ = nullptr;
    IOLock *lock_ = nullptr;
    uint32_t words_[kMaxSubmitWords] = {};
    Ticket tickets_[kTicketCount] = {};
    uint32_t ticketHead_ = 0;
    uint32_t ticketTail_ = 0;
    uint32_t laneSubmitted_[Count] = {};
    uint32_t laneDone_[Count] = {};
    uint64_t used_[Count] = {};
    unsigned current_ = Desktop;
    bool stopped_ = false;
    uint32_t submitErrors_ = 0;
    GpuTimes switches_{};
};

// ---------- Global state ----------
struct TurnipState {
    BoardOps ops;
    GpuDevice device;
    GpuSpace space;
    IcelandWalkerState walker;
    IcelandTurnipRings rings;
    GpuRange kbufRanges[GpuBufferCount];
    GpuMemory kbufMem[GpuBufferCount];
    GpuCall *retireCall = nullptr;
    char descBuf[2048];
    bool active = false;
};

static TurnipState gTurnip;

void IcelandTurnipRings::look() {
    if (pollCompleted() && gTurnip.retireCall) {
        GpuCallEnter(gTurnip.retireCall);
    }
}

static IOReturn powerAcquire(void *) {
    if (gTurnip.ops.isSleeping && gTurnip.ops.isSleeping()) return kIOReturnBusy;
    if (gTurnip.device.lost()) return kIOReturnNotResponding;
    return kIOReturnSuccess;
}
static void powerRelease(void *) {}
static bool powerAwake(void *) {
    return gTurnip.ops.isAwake ? gTurnip.ops.isAwake() : true;
}
static void powerPlaced(void *) {
    if (gTurnip.ops.notifyWork) gTurnip.ops.notifyWork();
}
static bool powerPolled(void *) { return false; }
static void powerRingFailed(void *) {
    if (gTurnip.ops.logLine) gTurnip.ops.logLine("[turnip] ring_failed -> marking device lost\n");
    gTurnip.device.lose();
}
static void powerLog(const char *line) {
    if (!line) return;
    if (gTurnip.ops.logLine) {
        gTurnip.ops.logLine("[turnip] ");
        gTurnip.ops.logLine(line);
    }
}

static void retireThunk(void *, void *) {
    gTurnip.rings.pollCompleted();
    gTurnip.device.retired();
}

static void pairClock() {
    if (!gTurnip.ops.gpuRd64) return;
    const uint64_t cpu0 = mach_absolute_time();
    const uint64_t gpuTicks = gTurnip.ops.gpuRd64(A840_CP_ALWAYS_ON_COUNTER);
    (void)cpu0;
    gTurnip.device.setClock(gpuTicks, mach_absolute_time());
}

static void tickerThread(void *, wait_result_t) {
    for (unsigned round = 1;; ++round) {
        IOSleep(1000);
        if (!gTurnip.active) return;
        pairClock();
        gTurnip.rings.pollCompleted();
        gTurnip.device.completed();
        gTurnip.device.retired();
        gTurnip.device.tick();
        if ((round <= 120 && round % 15 == 0) || (round > 120 && round % 30 == 0)) {
            size_t n = gTurnip.device.describe(gTurnip.descBuf, sizeof(gTurnip.descBuf) - 1);
            if (n >= sizeof(gTurnip.descBuf)) n = sizeof(gTurnip.descBuf) - 1;
            gTurnip.descBuf[n] = '\0';
            char line[256];
            for (char *p = gTurnip.descBuf; *p;) {
                char *nl = strchr(p, '\n');
                if (nl) *nl = '\0';
                snprintf(line, sizeof line, "%s\n", p);
                powerLog(line);
                if (!nl) break;
                p = nl + 1;
            }
            uint32_t rd[4] = {};
            gTurnip.rings.diag(rd);
            const uint32_t sw = &iceland_tm_scache ? iceland_tm_scache[0] : 0u;
            const uint32_t swe = &iceland_tm_scache ? iceland_tm_scache[1] : 0u;
            const uint32_t ssig = &iceland_tm_scache ? iceland_tm_scache[2] : 0u;
            const uint32_t srel = &iceland_tm_scache ? iceland_tm_scache[3] : 0u;
            snprintf(line, sizeof line, "rings=(%u/%u, %u/%u) scache=(w=%u we=%u sig=%u rel=%u)\n",
                     rd[0], rd[1], rd[2], rd[3], sw, swe, ssig, srel);
            powerLog(line);
        }
    }
}

} // namespace

extern "C" IOReturn iceland_turnip_start(
    IOService *accelerator,
    volatile uint8_t *smmu_va,
    uint64_t smmu_cb0_offset,
    uint32_t chip_id,
    unsigned input_bits,
    unsigned output_bits,
    const NativeAdrenoGpuBuffer *kbufs,
    unsigned kbuf_count,
    uint32_t (*gpu_rd32)(uint32_t reg),
    void (*gpu_wr32)(uint32_t reg, uint32_t val),
    uint64_t (*gpu_rd64)(uint32_t reg),
    IOReturn (*ring_submit)(uint32_t context, const uint32_t *words, size_t count, uint32_t *seq),
    uint32_t (*ring_completed)(void),
    bool (*is_sleeping)(void),
    bool (*is_awake)(void),
    void (*notify_work)(void),
    void (*log_line)(const char *line))
{
    if (!accelerator || !smmu_va || !smmu_cb0_offset || !kbufs || !kbuf_count)
        return kIOReturnBadArgument;

    gTurnip.ops = {
        smmu_va, smmu_cb0_offset, gpu_rd32, gpu_wr32, gpu_rd64,
        ring_submit, ring_completed, is_sleeping, is_awake, notify_work,
        log_line ? log_line : defaultLog,
    };

    if (!gTurnip.rings.init(&gTurnip.ops)) return kIOReturnNoMemory;
    gTurnip.walker.smmuVa = smmu_va;
    gTurnip.walker.cb0Off = smmu_cb0_offset;
    gTurnip.walker.lock = IOLockAlloc();
    if (!gTurnip.walker.lock) return kIOReturnNoMemory;
    gTurnip.retireCall = GpuCallAllocate(retireThunk, nullptr);
    if (!gTurnip.retireCall) return kIOReturnNoMemory;

    // 1. Prepare GpuSpace over the full VA window; pool starts at 4 GiB to stay clear of fixed firmware/ring IOVAs.
    const unsigned inBits = (input_bits >= 36 && input_bits <= 48) ? input_bits : 48u;
    const unsigned outBits = (output_bits >= 36 && output_bits <= 40) ? output_bits : 36u;
    const uint64_t totalBytes = (inBits == 48) ? (UINT64_C(1) << 40) : (UINT64_C(1) << inBits);
    const uint64_t poolStart = UINT64_C(0x100000000);
    const uint64_t poolEnd = totalBytes - UINT64_C(0x10000000);
    GpuSpaceConfig spaceCfg{inBits, outBits, totalBytes, poolStart, poolEnd};
    uint64_t rootPa = 0;
    IOReturn rc = gTurnip.space.prepare(spaceCfg, &rootPa);
    if (rc) {
        char line[128];
        snprintf(line, sizeof line, "GpuSpace::prepare failed: 0x%x (in=%u out=%u)\n", unsigned(rc), inBits, outBits);
        powerLog(line);
        return rc;
    }

    // Attach walker before map() (GpuSpace::mapRuns requires attached_ == true);
    // hardware CB0 TTBR0 switch happens below after all 12 kernel buffers are mapped.
    GpuWalker walker{
        &gTurnip.walker,
        rootPa,
        walkerFlush,
        walkerStill,
        walkerSettle,
        walkerFault,
        walkerDiscard,
    };
    rc = gTurnip.space.attach(walker);
    if (rc) return rc;

    // 2. Reserve & map existing fixed kernel buffers (SQE, Ring0, Memptrs0, Pwrup, Scratch, ..., AQE) into GpuSpace
    //    at their exact existing IOVAs using their physical addresses directly.
    unsigned mappedCount = 0;
    for (unsigned i = 0; i < kbuf_count && i < GpuBufferCount; ++i) {
        if (!kbufs[i].iova || !kbufs[i].physical || !kbufs[i].bytes) continue;
        IOMemoryDescriptor *md = IOMemoryDescriptor::withPhysicalAddress(
            kbufs[i].physical, kbufs[i].bytes, kIODirectionInOut);
        if (!md) return kIOReturnNoMemory;
        rc = gTurnip.kbufMem[i].import(md, 0, size_t(kbufs[i].bytes), outBits);
        md->release();
        if (rc) return rc;
        rc = gTurnip.kbufMem[i].wire();
        if (rc) return rc;
        rc = gTurnip.space.reserveAt(&gTurnip.kbufRanges[i], kbufs[i].iova, kbufs[i].bytes);
        if (rc) return rc;
        const bool isCode = (i == 0 || i == 11); // SQE / AQE
        const GpuAccess acc{static_cast<unsigned>(isCode ? (ArmSmmu4KRead | ArmSmmu4KExecute) : (ArmSmmu4KRead | ArmSmmu4KWrite)), true};
        rc = gTurnip.space.map(&gTurnip.kbufRanges[i], gTurnip.kbufMem[i], acc);
        if (rc) return rc;
        mappedCount++;
    }

    // 3. Switch SMMU CB0 TTBR0 atomically to TurnipMetal's root page table (preserving ASID and TCR/MAIR/ACTLR).
    volatile uint32_t *cb = reinterpret_cast<volatile uint32_t *>(smmu_va + smmu_cb0_offset);
    const uint64_t oldTtbr0 = *reinterpret_cast<volatile uint64_t *>(smmu_va + smmu_cb0_offset + 0x20);
    const uint64_t asidMask = UINT64_C(0xffff) << 48;
    const uint64_t newTtbr0 = (oldTtbr0 & asidMask) | (rootPa & UINT64_C(0x0000fffffffff000));
    *reinterpret_cast<volatile uint64_t *>(smmu_va + smmu_cb0_offset + 0x20) = newTtbr0;
    __asm__ volatile("dsb sy" ::: "memory");
    gTurnip.walker.tlbiAll();
    (void)cb;

    // 4. Configure and start TurnipMetal's GpuDevice.
    GpuDeviceConfig cfg{};
    cfg.rings = &gTurnip.rings;
    cfg.space = &gTurnip.space;
    cfg.power = {
        nullptr,
        powerAcquire,
        powerRelease,
        powerAwake,
        powerPlaced,
        powerPolled,
        powerRingFailed,
        powerLog,
    };
    cfg.info.chip_id = chip_id;
    cfg.info.flags = GpuInfoCached | GpuInfoRayTracing;
    cfg.info.gmem_base = 0x4000000ull;
    cfg.info.gmem_bytes = 18u << 20;
    cfg.info.uche_trap_base = 0x1fffffffff000ull;
    cfg.info.highest_bank_bit = 16;
    cfg.info.ubwc_swizzle = 6;
    cfg.info.ubwc_version = 6;
    cfg.info.macrotile_mode = 1; // FDL_MACROTILE_8_CHANNEL
    cfg.info.cores = 6;
    cfg.info.max_bo_bytes = UINT64_C(4) << 30;
    cfg.info.budget_bytes = UINT64_C(5) << 30;
    cfg.output_bits = outBits;
    cfg.render_reserve = UINT64_C(256) << 20;

    rc = GpuStart(&gTurnip.device, accelerator, cfg);
    if (rc) {
        char line[128];
        snprintf(line, sizeof line, "GpuStart failed: 0x%x\n", unsigned(rc));
        powerLog(line);
        return rc;
    }

    pairClock();
    __atomic_store_n(&gTurnip.active, true, __ATOMIC_RELEASE);

    thread_t thread = THREAD_NULL;
    if (kernel_thread_start(tickerThread, nullptr, &thread) == KERN_SUCCESS) {
        thread_deallocate(thread);
    }

    char line[192];
    snprintf(line, sizeof line,
             "ACTIVE chip=0x%08x kbufs=%u ttbr0=0x%llx->0x%llx pool=[0x%llx..0x%llx] budget=%lluMiB\n",
             chip_id, mappedCount,
             (unsigned long long)oldTtbr0, (unsigned long long)newTtbr0,
             (unsigned long long)poolStart, (unsigned long long)poolEnd,
             (unsigned long long)(cfg.info.budget_bytes >> 20));
    powerLog(line);
    return kIOReturnSuccess;
}

extern "C" bool iceland_turnip_active(void) {
    return __atomic_load_n(&gTurnip.active, __ATOMIC_ACQUIRE);
}

extern "C" IOReturn iceland_turnip_wait_surface(const void *surface, uint64_t timeout_ns) {
    if (!__atomic_load_n(&gTurnip.active, __ATOMIC_ACQUIRE) || !surface) return kIOReturnSuccess;
    GpuRun run{};
    return gTurnip.device.waitSurface(surface, mach_absolute_time() + GpuNsToAbs(timeout_ns), &run);
}

extern "C" void iceland_turnip_irq(void) {
    if (!__atomic_load_n(&gTurnip.active, __ATOMIC_ACQUIRE)) return;
    gTurnip.rings.pollCompleted();
    gTurnip.device.completed();
    if (gTurnip.retireCall) GpuCallEnter(gTurnip.retireCall);
}

extern "C" void iceland_turnip_fault(uint64_t iova) {
    if (!__atomic_load_n(&gTurnip.active, __ATOMIC_ACQUIRE)) return;
    gTurnip.device.faulted(iova);
}

extern "C" IOReturn iceland_turnip_new_user_client(
    IOService *provider,
    void *owningTask,
    void *securityID,
    uint32_t type,
    OSDictionary *properties,
    IOUserClient **handler)
{
    const IOReturn rc = GpuNewUserClient(provider, static_cast<task_t>(owningTask), securityID, type, properties, handler);
    if (rc != kIOReturnSuccess) {
        static uint32_t sUcErrs = 0;
        const uint32_t n = __atomic_fetch_add(&sUcErrs, 1u, __ATOMIC_RELAXED);
        if (n < 16) {
            char line[96];
            snprintf(line, sizeof line, "newUserClient err #%u type=%u rc=0x%x\n", n + 1, type, unsigned(rc));
            powerLog(line);
        }
    }
    return rc;
}

#endif // ICELAND_TURNIP_METAL
