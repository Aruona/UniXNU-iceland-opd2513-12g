// SPDX-License-Identifier: MIT
// Bridge between TurnipMetal v1.1.0 kernel core (GpuDevice/GpuSpace/GpuUserClient) and
// OPD2513 (SM8850P / Adreno 840) verified hardware bring-up in IcelandGpuPower.cpp.
#ifndef ICELAND_TURNIP_BRIDGE_H
#define ICELAND_TURNIP_BRIDGE_H
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <IOKit/IOReturn.h>

class IOService;
class IOUserClient;
class OSDictionary;
struct NativeAdrenoGpuBuffer;

#ifdef __cplusplus
extern "C" {
#endif

// Called by IcelandGpuPower.cpp after run10() completes CP_INIT, zapLoad(), SetSecureMode,
// HWCG, and SPI 332 IRQ attach, right before AGXAccelerator::registerService().
// Switches SMMU CB0 TTBR0 to TurnipMetal's GpuSpace page table, maps the fixed kernel
// buffers, and starts GpuDevice + clock-pairing ticker thread.
IOReturn iceland_turnip_start(
    IOService *accelerator,
    volatile uint8_t *smmu_va,
    uint64_t smmu_cb0_offset,
    uint32_t chip_id,
    unsigned input_bits,
    unsigned output_bits,
    const struct NativeAdrenoGpuBuffer *kbufs,
    unsigned kbuf_count,
    uint32_t (*gpu_rd32)(uint32_t reg),
    void (*gpu_wr32)(uint32_t reg, uint32_t val),
    uint64_t (*gpu_rd64)(uint32_t reg),
    IOReturn (*ring_submit)(uint32_t context, const uint32_t *words, size_t count, uint32_t *seq),
    uint32_t (*ring_completed)(void),
    bool (*is_sleeping)(void),
    bool (*is_awake)(void),
    void (*notify_work)(void),
    void (*log_line)(const char *line));

// Returns true once iceland_turnip_start() succeeded.
bool iceland_turnip_active(void);

// Waits up to timeout_ns for the latest TurnipMetal GPU write to an IOSurface to retire.
IOReturn iceland_turnip_wait_surface(const void *surface, uint64_t timeout_ns);

// Called from SPI 332 fence interrupt handler (gpuIrq).
void iceland_turnip_irq(void);

// Called on SMMU CB0 page fault (optional).
void iceland_turnip_fault(uint64_t iova);

// Called by AGXAccelerator::newUserClient when iceland_turnip_active() is true.
IOReturn iceland_turnip_new_user_client(
    IOService *provider,
    void *owningTask,
    void *securityID,
    uint32_t type,
    OSDictionary *properties,
    IOUserClient **handler);

#ifdef __cplusplus
}
#endif

#endif // ICELAND_TURNIP_BRIDGE_H
