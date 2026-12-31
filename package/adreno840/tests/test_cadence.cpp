// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../IcelandGpuCadence.h"

#include <cassert>

int main() {
    IcelandGpuCadence cadence;
    constexpr uint64_t period = 8333;
    uint64_t now = 100000;

    assert(!cadence.noteFrame(now, period));
    for (unsigned i = 0; i != 7; ++i) {
        now += 2 * period;
        assert(!cadence.noteFrame(now, period));
    }
    now += 2 * period;
    assert(cadence.noteFrame(now, period));

    constexpr uint64_t stale = 70000;
    assert(IcelandGpuCadence::quiet(now, now, stale, true, false, false, 10, 1));
    assert(!IcelandGpuCadence::quiet(now, now, stale, true, true, false, 10, 1));
    assert(!IcelandGpuCadence::quiet(now, now, stale, true, false, true, 10, 1));
    assert(!IcelandGpuCadence::quiet(now, now, stale, true, false, false, 25, 1));
    assert(!IcelandGpuCadence::quiet(now, now, stale, true, false, false, 10, 2));

    now += period;
    assert(!cadence.noteFrame(now, period));
    assert(!IcelandGpuCadence::quiet(now, now, stale, false, false, false, 10, 1));
    assert(!IcelandGpuCadence::quiet(now + stale - 1, now, stale, false, false, false, 10, 1));
    assert(IcelandGpuCadence::quiet(now + stale, now, stale, false, false, false, 10, 1));
    assert(!IcelandGpuCadence::quiet(now + stale, 0, stale, false, false, false, 10, 1));
    assert(!IcelandGpuCadence::quiet(now, now + 1, stale, false, false, false, 10, 1));

    assert(!cadence.noteFrame(now + 16667, 16667));
    assert(!cadence.noteFrame(now + 1, 16667));
    assert(!cadence.noteFrame(now + 200000, 16667));
    return 0;
}
